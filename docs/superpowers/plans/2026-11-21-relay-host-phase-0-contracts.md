# Relay Host Phase 0: Contract Checks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move Relay's source into a git repository, then build a contract suite that can be run again and again. The suite proves the six things Relay Host depends on (design section 10) against the real installed Claude Code.

**Architecture:**
- **Sandbox.** It lives under `~/.relay-contracts` and holds a stand-in shared Claude home, two plan folders made by 0.3's `Store.prepare_profile`, and a test project. Nothing touches the real `~/.claude`.
- **Contracts.** Each contract starts an interactive `claude` in a private tmux server, with a `--settings` overlay. The overlay's hooks and status line all call one recorder script.
- **Recorder.** It writes every event to a JSON-lines file per session. When control files tell it to, it answers permission requests and questions.
- **Runner.** It runs the contracts, prints a table, and saves results per Claude Code version. The same suite later decides whether the mini may upgrade Claude Code.

**Tech Stack:** Python 3.9 standard library (`/usr/bin/python3`), `unittest`, tmux 3.5a, git 2.43, the official `claude` CLI (2.1.319 installed), launchd.

**Spec:** `docs/superpowers/specs/2026-11-21-relay-host-design.html`. Task 1 copies it there from this session's folder. A published copy is at https://claude.ai/artifact/PSpfjpkSnLXG8GCzfZR1vE. Read sections 4.1–4.4 and 10 before starting.

This plan covers Phase 0 only. The design's later phases each get their own plan, and Phase 1's plan is written from this one's results.

## Global Constraints

- Python 3 standard library only, on `/usr/bin/python3` (3.9.6). Start every module with `from __future__ import annotations`.
- Never read, copy or move sign-in tokens. Every plan signs in with `claude auth login --claudeai`, never with a setup-token: “A `setup-token` can't report usage limits or run Remote Control.”
- Never touch the real `~/.claude`, `~/.claude.json` or `~/Library/Application Support/Claude Relay`. Everything lives under `~/.relay-contracts`, which `RELAY_CONTRACTS_ROOT` can override.
- Never use `claude mcp remove`. Never print MCP definitions; report tool names and counts only.
- Never replay real prompts. Contract prompts are the fixed strings in this plan, run with `--model haiku`.
- No flags that bypass permissions: never `--dangerously-skip-permissions`, never `bypassPermissions`.
- The overlay sets `autoContinueAtUsageLimit: false`.
- tmux runs on its own sockets: `-L relay-contracts`, and `-L relay-contracts-bg` for C6. Both set `remain-on-exit on`.
- Every `claude` runs under `/usr/bin/env -i` with only the variables from `claude.plan_env()`, so this session's own `CLAUDE_*` variables never leak in.
- Every wait has a timeout. On every exit, including Ctrl+C, the runner kills both contract tmux servers, so no `claude` keeps running and spending usage.
- A contract's pass criteria are the spec's, copied verbatim into its task. A contract that misses them is a finding, not a bug. Record it with what was observed, and don't change the contract to make it pass.
- Results are saved per Claude Code version at `Contracts/results/<version>.json` and committed.

## Review Focus

1. **A run that hangs or is interrupted leaves `claude` running and spending usage.** Every wait must time out, and every exit path, Ctrl+C included, must kill both contract tmux servers. Test: Task 5, `test_runner_kills_servers_on_keyboard_interrupt`.
2. **Running before the plans are signed in.** The run must stop at once and print the exact sign-in command for each plan that isn't signed in, never sit at a login screen. Test: Task 5, `test_preflight_reports_signin_commands`.
3. **The sandbox points into the real Claude home**, through a bad `RELAY_CONTRACTS_ROOT` or a path inside `~/.claude`. It must refuse before writing anything. Test: Task 2, `test_sandbox_refuses_real_claude_home`.
4. **Stale state from an earlier run**, such as an old control file that auto-approves permissions or an old tmux server. Each run must start clean. Tests: Task 3, `test_control_files_are_per_session` and `test_decision_file_is_used_once`; Task 5, `test_runner_clears_previous_server`.
5. **A harness error reported as a contract failure, or the reverse.** An exception in the harness must report `ERROR`. Only a contract that ran and missed its criteria reports `FAIL`. Test: Task 5, `test_harness_exception_is_error_not_fail`.

---

## File Structure

```
~/Developer/relay/                        new git repository (Task 1)
  Engine/ Sources/ Tests/ docs/ scripts/ …  Relay 0.3.2, imported unchanged
  docs/superpowers/specs/2026-11-21-relay-host-design.html
  docs/superpowers/plans/2026-11-21-relay-host-phase-0-contracts.md
  Contracts/
    __init__.py            empty
    README.md              what the suite touches, signing in, running it
    sandbox.py             sandbox paths, plan folders, trust seeding, overlay
    recorder.py            hook and status-line command; answers from control files
    events.py              read and wait on recorded events
    tmux_session.py        private tmux server: start, paste, capture, stop, respawn
    claude.py              binary, version, plan env, launch args, auth status
    report.py              ContractResult, Context, results file, table
    run.py                 preflight, contract selection, cleanup
    c1_prompt_delivery.py  c2_approvals.py  c3_live_progress.py
    c4_cross_plan_resume.py  c5_usage_signal.py  c6_background_signin.py
    background_probe.py    what the C6 LaunchAgent runs
    results/               <claude version>.json
  Tests/
    test_contracts_sandbox.py  test_contracts_recorder.py
    test_contracts_tmux.py     test_contracts_runner.py
```

Every `Tests/test_contracts_*.py` file starts with the same two lines. They make `Contracts` and `Engine` importable when the tests are run with `discover -s Tests`:

```python
import sys; from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "Engine")]
```

`Contracts/sandbox.py` and `Contracts/claude.py` put `REPO / "Engine"` on `sys.path` in the same way, where `REPO = Path(__file__).resolve().parents[1]`, and then `import storage`. 0.3 also ships `Tests/fake_claude.py`. Phase 0 doesn't need it; Phase 1 will reuse it.

---

### Task 1: Relay repository

**Files:**
- Create: `~/Developer/relay/`, a copy of `~/Documents/Codex/2026-11-19/can-you-help-me-build-a/outputs/Relay/`
- Create: `~/Developer/relay/.gitignore`
- Create: `docs/superpowers/specs/2026-11-21-relay-host-design.html`, copied from `/Users/charles/Library/Application Support/Claude Relay/Desktop/desktop-profiles/876df93cb94f/scratch-workspaces/e5e6df60-b6f6-48ab-85a1-236803c02da9/45249e2e-2e48-4941-b094-f96d6665f4a0/scratch-2026-11-20-67b52b/design/relay-host-design.html`
- Create: `docs/superpowers/plans/2026-11-21-relay-host-phase-0-contracts.md`, this file, copied from the same session folder's `docs/superpowers/plans/`

**Interfaces:**
- Produces: the repository root `~/Developer/relay` (`REPO` in later tasks), on branch `relay-host-phase-0`.

- [ ] **Step 1: Download every iCloud-offloaded file.** Most files under `Tests/` and `scripts/` are offloaded right now.

Run: `brctl download "$HOME/Documents/Codex/2026-11-19/can-you-help-me-build-a/outputs/Relay"`. If `brctl` doesn't exist, use `fileproviderctl materialize` on the same path. Never `cat`, `wc` or `find -exec` an offloaded file to force it down: that can hang the shell.

- [ ] **Step 2: Confirm nothing is still offloaded**

Run: `ls -lOR "$HOME/Documents/Codex/2026-11-19/can-you-help-me-build-a/outputs/Relay" | grep -c dataless`
Expected: `0`. If it isn't, repeat Step 1. If it's still above 0 after 10 minutes, stop and tell Charles.

- [ ] **Step 3: Copy the source into the repository**

Run: `mkdir -p ~/Developer/relay && rsync -a --exclude '__pycache__' --exclude '.build' --exclude '.DS_Store' "$HOME/Documents/Codex/2026-11-19/can-you-help-me-build-a/outputs/Relay/" ~/Developer/relay/`

The iCloud copy stays as it is.

- [ ] **Step 4: Write `.gitignore`** containing exactly these lines: `__pycache__/`, `.build/`, `.DS_Store`, `*.zip`.

- [ ] **Step 5: Run the imported Python tests**

Run: `cd ~/Developer/relay && /usr/bin/python3 -B -m unittest discover -s Tests 2>&1 | tail -3`
Expected: `OK`. Write down the test count for the commit message. If anything fails, it failed before this work: stop and show Charles the output.

- [ ] **Step 6: Copy in the spec and this plan.** Use the two paths under **Files**, quoting them, since the session folder's path contains spaces.

- [ ] **Step 7: Make the import commit, then branch**

```bash
cd ~/Developer/relay
git init -b main && git add -A
git commit -m "Import Relay 0.3.2 source and the Relay Host design"
git switch -c relay-host-phase-0
```

---

### Task 2: Contract sandbox

**Files:**
- Create: `Contracts/__init__.py` (empty), `Contracts/sandbox.py`
- Test: `Tests/test_contracts_sandbox.py`

**Interfaces:**
- Consumes (from `Engine/storage.py`): `Store(root, default)`, `Store.prepare_profile(account_id) -> Path`, `Store.portable_conflicts(path) -> list`, `atomic_json(path, value)`, `read_json(path, default)`.
- Produces:
  - `ROOT_ENV = "RELAY_CONTRACTS_ROOT"`, `DEFAULT_ROOT = Path.home() / ".relay-contracts"`
  - `class SandboxError(Exception)`
  - `@dataclass(frozen=True) class Sandbox: root: Path; home: Path; relay_home: Path; project: Path; events: Path; overlay: Path`. Here `home = root/"home"`, `relay_home = root/"relay"`, `project = root/"project"`, `events = root/"events"` and `overlay = root/"overlay.json"`.
  - `make_sandbox(root: Path | None = None) -> Sandbox`. It uses `root`, else `$RELAY_CONTRACTS_ROOT`, else `DEFAULT_ROOT`. It creates `home/`, `relay/`, `project/`, `events/` and `events/control/`. It seeds `home/CLAUDE.md` with `# Relay contracts sandbox\n` and `home/settings.json` with `{}` only if each is missing, so no link starts out dangling. It raises `SandboxError` when the resolved root is inside `Path.home()/".claude"` or inside `Path.home()/"Library/Application Support/Claude Relay"`.
  - `store(sb: Sandbox) -> Store` returns `Store(root=sb.relay_home, default=sb.home)`.
  - `make_plan(sb: Sandbox, plan_id: str) -> Path` returns `store(sb).prepare_profile(plan_id)`, a folder under `sb.relay_home/"profiles"`. The folder name comes from 0.3's `identifier()`; don't assume it.
  - `seed_trust(plan_dir: Path, project: Path) -> None` sets `projects[str(project.resolve())]["hasTrustDialogAccepted"] = True` and `hasCompletedOnboarding = True` in `plan_dir/".claude.json"`, and keeps every other key.
  - `HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse", "Notification", "Stop", "StopFailure", "SubagentStop", "PreCompact", "SessionEnd")`, the spec's list from section 4.2
  - `TOOL_EVENTS = ("PreToolUse", "PermissionRequest", "PostToolUse")`, which get `"matcher": "*"`
  - `RECORDER = REPO/"Contracts"/"recorder.py"`
  - `write_overlay(sb: Sandbox, python: str = "/usr/bin/python3") -> Path` writes `sb.overlay` as follows:
    - `hooks`: one entry per event in `HOOK_EVENTS`, each running `{python} -I {RECORDER} hook --events {sb.events}` (parts quoted with `shlex.quote`) with `"timeout": 1800`;
    - `statusLine`: `{"type": "command", "command": "… statusline --events …"}`;
    - `"autoContinueAtUsageLimit": false`;
    - `"permissions": {"allow": ["Bash(echo:*)"]}`.

- [ ] **Step 1: Write the failing tests**

```python
class SandboxTests(unittest.TestCase):
    def setUp(self): self.tmp = Path(tempfile.mkdtemp()); self.sb = sandbox.make_sandbox(self.tmp / "root")
    def test_make_sandbox_creates_layout(self):
        for p in (self.sb.home, self.sb.relay_home, self.sb.project, self.sb.events / "control"):
            self.assertTrue(p.is_dir())
        self.assertEqual((self.sb.home / "settings.json").read_text(), "{}")
    def test_sandbox_refuses_real_claude_home(self):
        for bad in (Path.home() / ".claude" / "x", Path.home() / "Library/Application Support/Claude Relay" / "x"):
            with self.assertRaises(sandbox.SandboxError): sandbox.make_sandbox(bad)
    def test_make_plan_links_into_sandbox_home(self):
        plan = sandbox.make_plan(self.sb, "a")
        self.assertEqual((plan / "projects").resolve(), (self.sb.home / "projects").resolve())
        self.assertEqual(sandbox.store(self.sb).portable_conflicts(plan), [])
        self.assertTrue(json.loads((plan / ".claude.json").read_text())["hasCompletedOnboarding"])
    def test_seed_trust_keeps_other_keys(self):
        plan = sandbox.make_plan(self.sb, "a")
        (plan / ".claude.json").write_text(json.dumps({"theme": "dark", "projects": {}}))
        sandbox.seed_trust(plan, self.sb.project)
        data = json.loads((plan / ".claude.json").read_text())
        self.assertEqual(data["theme"], "dark")
        self.assertIs(data["projects"][str(self.sb.project.resolve())]["hasTrustDialogAccepted"], True)
    def test_overlay_hooks_every_event_and_stays_in_sandbox(self):
        data = json.loads(sandbox.write_overlay(self.sb).read_text())
        self.assertEqual(set(data["hooks"]), set(sandbox.HOOK_EVENTS))
        for event, entries in data["hooks"].items():
            command = entries[0]["hooks"][0]["command"]
            self.assertIn(str(self.sb.events), command); self.assertIn("recorder.py", command)
        self.assertIs(data["autoContinueAtUsageLimit"], False)
        text = sandbox.write_overlay(self.sb).read_text()
        self.assertNotIn("/.claude/", text); self.assertNotIn("bypassPermissions", text); self.assertNotIn("dangerously", text)
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `cd ~/Developer/relay && /usr/bin/python3 -B -m unittest discover -s Tests -p 'test_contracts_sandbox.py' -v`
Expected: an import error for `Contracts.sandbox`.

- [ ] **Step 3: Implement `Contracts/sandbox.py`** with the interfaces above. Write JSON with `storage.atomic_json`, and compare resolved paths with `Path.resolve()` before creating anything.

- [ ] **Step 4: Run the tests and confirm they pass**

Same command. Expected: `OK` (5 tests).

- [ ] **Step 5: Commit**

```bash
git add Contracts/__init__.py Contracts/sandbox.py Tests/test_contracts_sandbox.py
git commit -m "Contracts: sandbox with plan folders, trust seeding and overlay"
```

### Task 3: Hook and status-line recorder

**Files:**
- Create: `Contracts/recorder.py` (standard library only; it runs with `python3 -I`, so it can't import `Engine`)
- Test: `Tests/test_contracts_recorder.py`

**Interfaces:**
- Produces:
  - **Record format.** One JSON line per event, `{"t": float, "kind": "hook" | "statusline", "event": str, "data": dict}`, in `events/<session_id>.jsonl`. `event` is `data["hook_event_name"]`, or `"statusline"` for status-line calls. A missing `session_id` goes to `events/unknown.jsonl`.
  - **Control files**, written by contracts and read here, all under `events/control/`:
    - `<session_id>.permission.json` holds `{"mode": "allow" | "deny" | "hold", "message": str}`.
    - `<session_id>.decision.json` holds `{"behavior": "allow" | "deny", "message": str}`. It is read only in `hold` mode, then deleted, so it is used once.
    - `<session_id>.answers.json` holds `{"labels": [str, …]}`, one label per question, in order.
    - `<session_id>.plan.json` holds `{"approve": true}`, which approves `ExitPlanMode`.
  - `record(events: Path, kind: str, data: dict, now: float) -> Path` appends one line while holding `fcntl.flock`.
  - `permission_output(behavior: str, message: str | None = None) -> dict` returns `{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": behavior}}}`. When `behavior == "deny"` and a message is given, `"message"` is added to `decision`.
  - `question_output(tool_input: dict, labels: list[str]) -> dict` returns `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": {**tool_input, "answers": {q["question"]: label for q, label in zip(tool_input["questions"], labels)}}}}`.
  - `decide(events: Path, data: dict, poll: float = 0.2, limit: float = 1700.0) -> dict | None`:
    - For `PermissionRequest`, it follows the session's permission file. `hold` polls for the decision file until `limit`, then returns `None`. With no permission file, it also returns `None`, so Claude Code shows its own dialog.
    - For `PreToolUse` with `tool_name == "AskUserQuestion"` and an answers file, it returns `question_output`.
    - For `PreToolUse` with `tool_name == "ExitPlanMode"` and a plan file whose `approve` is true, it returns `plan_output`.
    - Otherwise it returns `None`.
  - `plan_output(tool_input: dict) -> dict` returns `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": tool_input}}`. The docs say “`AskUserQuestion` and `ExitPlanMode` need `updatedInput` paired with `"allow"`”.
  - `main(argv: list[str], stdin=sys.stdin, stdout=sys.stdout, now=time.time) -> int`:
    - `hook --events DIR` records first, then prints the result of `decide` as JSON when it isn't `None`.
    - `statusline --events DIR` records and prints `relay-contracts · {data["model"]["display_name"]}`, or just `relay-contracts` if that field is missing.
    - It always returns `0`. Input that isn't JSON is recorded as `{"raw": text}`: a hook that crashes must never break the session.

- [ ] **Step 1: Write the failing tests**

```python
def test_record_appends_one_line_per_event(self):
    recorder.record(self.ev, "hook", {"session_id": "s", "hook_event_name": "Stop"}, 1.0)
    recorder.record(self.ev, "statusline", {"session_id": "s"}, 2.0)
    lines = [json.loads(l) for l in (self.ev / "s.jsonl").read_text().splitlines()]
    self.assertEqual([(l["t"], l["event"]) for l in lines], [(1.0, "Stop"), (2.0, "statusline")])
def test_control_files_are_per_session(self):
    self.write("s1.permission.json", {"mode": "allow"})
    self.assertIsNone(recorder.decide(self.ev, {"session_id": "s2", "hook_event_name": "PermissionRequest"}))
    out = recorder.decide(self.ev, {"session_id": "s1", "hook_event_name": "PermissionRequest"})
    self.assertEqual(out["hookSpecificOutput"]["decision"]["behavior"], "allow")
def test_hold_waits_for_decision(self):
    self.write("s.permission.json", {"mode": "hold"})
    threading.Timer(0.3, self.write, ("s.decision.json", {"behavior": "deny", "message": "no"})).start()
    start = time.time(); out = recorder.decide(self.ev, {"session_id": "s", "hook_event_name": "PermissionRequest"}, poll=0.05)
    self.assertGreaterEqual(time.time() - start, 0.3)
    self.assertEqual(out["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "no"})
def test_decision_file_is_used_once(self):
    self.write("s.permission.json", {"mode": "hold"}); self.write("s.decision.json", {"behavior": "allow"})
    recorder.decide(self.ev, {"session_id": "s", "hook_event_name": "PermissionRequest"}, poll=0.05)
    self.assertFalse((self.ev / "control" / "s.decision.json").exists())
    self.assertIsNone(recorder.decide(self.ev, {"session_id": "s", "hook_event_name": "PermissionRequest"}, poll=0.05, limit=0.2))
def test_question_output_fills_answers(self):
    self.write("s.answers.json", {"labels": ["Blue"]})
    q = {"questions": [{"question": "Pick a color?", "options": [{"label": "Red"}, {"label": "Blue"}]}]}
    out = recorder.decide(self.ev, {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_input": q})
    self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow")
    self.assertEqual(out["hookSpecificOutput"]["updatedInput"]["answers"], {"Pick a color?": "Blue"})
    self.assertEqual(out["hookSpecificOutput"]["updatedInput"]["questions"], q["questions"])
def test_plan_approval_echoes_input(self):
    self.write("s.plan.json", {"approve": True})
    plan = {"plan": "1. Create plan-ok.txt"}
    out = recorder.decide(self.ev, {"session_id": "s", "hook_event_name": "PreToolUse", "tool_name": "ExitPlanMode", "tool_input": plan})
    self.assertEqual(out["hookSpecificOutput"], {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": plan})
def test_main_survives_bad_json(self):
    self.assertEqual(recorder.main(["hook", "--events", str(self.ev)], io.StringIO("not json"), io.StringIO()), 0)
    self.assertIn("raw", json.loads((self.ev / "unknown.jsonl").read_text())["data"])
def test_statusline_prints_one_line(self):
    out = io.StringIO()
    recorder.main(["statusline", "--events", str(self.ev)], io.StringIO(json.dumps({"session_id": "s", "model": {"display_name": "Haiku"}})), out)
    self.assertEqual(out.getvalue(), "relay-contracts · Haiku\n")
```

`self.ev` is a temporary events directory with `control/` inside it. `self.write(name, obj)` writes JSON into `control/`.

- [ ] **Step 2: Run them and confirm they fail**

Run: `/usr/bin/python3 -B -m unittest discover -s Tests -p 'test_contracts_recorder.py' -v`
Expected: an import error for `Contracts.recorder`.

- [ ] **Step 3: Implement `Contracts/recorder.py`** with the interfaces above. Record before deciding, so that a `PermissionRequest` line carries the time the request arrived.

- [ ] **Step 4: Run the tests and confirm they pass**

Expected: `OK` (8 tests).

- [ ] **Step 5: Commit**

```bash
git add Contracts/recorder.py Tests/test_contracts_recorder.py
git commit -m "Contracts: hook and status-line recorder with control files"
```

---

### Task 4: tmux driver and event waiting

**Files:**
- Create: `Contracts/tmux_session.py`, `Contracts/events.py`
- Test: `Tests/test_contracts_tmux.py`. Skip the whole file when `shutil.which("tmux")` is `None`. Each test uses its own socket, `relay-contracts-test-<pid>`, and kills it in `tearDown`.

**Interfaces:**
- Produces (`events.py`):
  - `read_events(path: Path) -> list[dict]`, which ignores a partly written last line.
  - `wait_for(path: Path, event: str, after: float = 0.0, predicate: Callable[[dict], bool] | None = None, timeout: float = 60.0, poll: float = 0.1) -> dict` returns the first record with `record["event"] == event`, `record["t"] >= after`, and a true `predicate`. If none arrives in time, it raises `TimeoutError(f"{event} not seen within {timeout:.0f}s")`.
  - `count(path: Path, event: str, after: float = 0.0) -> int`
- Produces (`tmux_session.py`):
  - `SOCKET = "relay-contracts"`, `BG_SOCKET = "relay-contracts-bg"`, `SESSION = "contracts"`, `TMUX_FLOOR = (3, 3)`
  - `tmux_version(binary: str = "tmux") -> tuple[int, int]`. For example, `"tmux 3.5a"` gives `(3, 5)`.
  - `process_start_time(pid: int) -> str | None`, read from `ps -o lstart= -p PID`
  - `class Tmux(socket: str = SOCKET, binary: str = "tmux")` has these methods:
    - `ensure_server() -> None` creates session `contracts` if `has-session` fails, then sets `remain-on-exit on` and `history-limit 20000` globally.
    - `start(name: str, argv: list[str], cwd: Path) -> int` opens a new window named `name` that runs `argv` (joined with `shlex.join`) in `cwd`, and returns the pane PID.
    - `respawn(name: str, argv: list[str], cwd: Path) -> int` runs `respawn-pane -k` in the same window and returns the new pane PID.
    - `pane_pid(name) -> int | None` and `pane_dead(name) -> bool`
    - `paste(name: str, text: str) -> None` runs `load-buffer -b relay -`, with the text on stdin, then `paste-buffer -p -d -b relay -t contracts:NAME`. The `-p` makes it a bracketed paste.
    - `enter(name) -> None` sends `send-keys Enter`.
    - `capture(name, lines: int = 200) -> str`
    - `stop(name, timeout: float = 10.0) -> bool` notes the pane PID and its start time, sends SIGTERM to its process group, and waits until that PID is gone or now has a different start time. After `timeout` it sends SIGKILL. It returns `True` once the process is gone.
    - `kill_server() -> None` ignores “no server running”.

- [ ] **Step 1: Write the failing tests**

```python
def test_paste_delivers_multiline_text_intact(self):
    # FAKE_TUI turns on bracketed paste (\x1b[?2004h), puts the tty in raw mode, and copies bytes to OUT until \x1b[201~
    self.tmux.start("w", ["/usr/bin/python3", str(FAKE_TUI), str(self.out)], self.tmp)
    time.sleep(0.5); self.tmux.paste("w", "line one\nline two")
    data = self.wait_file(self.out)
    self.assertTrue(data.startswith("\x1b[200~") and data.endswith("\x1b[201~"))
    self.assertEqual(data[6:-6].replace("\r", "\n"), "line one\nline two")
def test_capture_returns_screen_text(self):
    self.tmux.start("w", ["sh", "-c", "printf 'hello-capture\\n'; sleep 5"], self.tmp); time.sleep(0.5)
    self.assertIn("hello-capture", self.tmux.capture("w"))
def test_stop_kills_process_group_and_confirms_exit(self):
    self.tmux.start("w", ["sh", "-c", f"sleep 300 & echo $! > {self.pidfile}; wait"], self.tmp)
    child = int(self.wait_file(self.pidfile))
    self.assertTrue(self.tmux.stop("w")); self.assertTrue(self.tmux.pane_dead("w"))
    with self.assertRaises(ProcessLookupError): os.kill(child, 0)
def test_respawn_reuses_window(self):
    first = self.tmux.start("w", ["sleep", "300"], self.tmp); self.tmux.stop("w")
    second = self.tmux.respawn("w", ["sh", "-c", "printf 'second\\n'; sleep 5"], self.tmp); time.sleep(0.5)
    self.assertNotEqual(first, second); self.assertIn("second", self.tmux.capture("w"))
def test_kill_server_is_idempotent(self):
    self.tmux.kill_server(); self.tmux.kill_server()
def test_wait_for_times_out_with_event_name(self):
    with self.assertRaisesRegex(TimeoutError, "Stop"): events.wait_for(self.empty_file, "Stop", timeout=0.3)
def test_wait_for_respects_after_and_predicate(self):
    self.write_events([(1, "Stop", {}), (5, "Stop", {"x": 1}), (6, "Stop", {"x": 2})])
    self.assertEqual(events.wait_for(self.file, "Stop", after=2, predicate=lambda r: r["data"]["x"] == 2)["t"], 6)
```

`FAKE_TUI` is a small script written into the test's temporary folder in `setUpClass`.

- [ ] **Step 2: Run them and confirm they fail**

Run: `/usr/bin/python3 -B -m unittest discover -s Tests -p 'test_contracts_tmux.py' -v`
Expected: an import error for `Contracts.tmux_session`.

- [ ] **Step 3: Implement `Contracts/events.py` and `Contracts/tmux_session.py`** with the interfaces above. Make each tmux call with `subprocess.run([binary, "-L", socket, …], check=True, text=True, capture_output=True)`.

- [ ] **Step 4: Run the tests and confirm they pass**

Expected: `OK` (7 tests).

- [ ] **Step 5: Commit**

```bash
git add Contracts/events.py Contracts/tmux_session.py Tests/test_contracts_tmux.py
git commit -m "Contracts: private tmux driver and event waiting"
```

---

### Task 5: Claude helpers, report and runner

**Files:**
- Create: `Contracts/claude.py`, `Contracts/report.py`, `Contracts/run.py`, `Contracts/README.md`
- Test: `Tests/test_contracts_runner.py`. No real `claude` runs here: patch `claude.auth_status` and `Tmux.kill_server`.

**Interfaces:**
- Consumes: `storage.find_claude()`, all of Task 2, `Tmux` and `SOCKET`/`BG_SOCKET` from Task 4.
- Produces (`claude.py`):
  - `ENV_KEEP = ("HOME", "USER", "LOGNAME", "PATH", "SHELL", "TMPDIR", "LANG", "LC_ALL")`
  - `claude_bin() -> str` calls `storage.find_claude()`, which honours `RELAY_CLAUDE_BIN`.
  - `claude_version(binary: str | None = None) -> str` returns the first token of `claude --version`, for example `"2.1.319"`.
  - `plan_env(plan_dir: Path) -> dict[str, str]` returns the `ENV_KEEP` values from `os.environ`, plus `TERM=xterm-256color` and `CLAUDE_CONFIG_DIR=str(plan_dir)`.
  - `plan_command(plan_dir: Path, args: list[str]) -> list[str]` returns `["/usr/bin/env", "-i", *[f"{k}={v}" …], claude_bin(), *args]`.
  - `session_args(session_id: str, overlay: Path, resume: bool, model: str = "haiku", permission_mode: str = "default") -> list[str]` returns `["--resume" if resume else "--session-id", session_id, "--settings", str(overlay), "--model", model, "--permission-mode", permission_mode]`.
  - `auth_status(plan_dir: Path, timeout: float = 20.0) -> dict` returns the parsed output of `auth status --json`, or `{"loggedIn": False, "error": str}`.
  - `signin_command(plan_dir: Path) -> str` returns `CLAUDE_CONFIG_DIR=<quoted dir> <quoted claude> auth login --claudeai`.
- Produces (`report.py`):
  - `@dataclass class ContractResult: id: str; status: str; observed: dict; notes: str = ""`, where `status` is one of `"PASS"`, `"FAIL"`, `"ERROR"`.
  - `@dataclass class Context: sandbox: Sandbox; tmux: Tmux; plans: dict[str, Path]; long: bool = False`
  - `write_results(results: list[ContractResult], version: str, out_dir: Path) -> Path` writes `out_dir/f"{version}.json"` as `{"claudeVersion": version, "ranAt": <ISO 8601>, "results": {id: asdict(r)}}`. It merges by contract ID with an existing file.
  - `render_table(results: list[ContractResult]) -> str` prints one line per contract: ID, status, then the notes.
- Produces (`run.py`):
  - `MODULES = {"C1": "c1_prompt_delivery", "C2": "c2_approvals", "C3": "c3_live_progress", "C4": "c4_cross_plan_resume", "C5": "c5_usage_signal", "C6": "c6_background_signin"}`. Each module is imported only when its contract runs, so it can be added later.
  - `preflight(plans: dict[str, Path], tmux_bin: str = "tmux") -> list[str]` returns one problem per line:
    - when tmux is older than `TMUX_FLOOR`;
    - when `claude` can't be found;
    - for each plan that isn't signed in: `f"Plan {plan_id} isn't signed in. Run: {signin_command(plan_dir)}"`.
  - `run_one(contract_id: str, ctx: Context) -> ContractResult`. Any exception becomes `ContractResult(contract_id, "ERROR", {}, f"harness error: {type(e).__name__}: {e}")`.
  - `main(argv: list[str] | None = None) -> int` takes the contract IDs to run (all by default) plus `--long`, `--check` and `--root PATH`. It runs these steps in order:
    1. `make_sandbox`, then `make_plan` for `a` and `b`.
    2. `seed_trust` for both plans, then `write_overlay`.
    3. Kill both contract tmux servers.
    4. `preflight`. If it finds problems, print each and return `2`. With `--check`, print `Ready` and return `0`.
    5. Run the contracts inside `try/finally`; the `finally` kills both servers.
    6. Write the results to `REPO/"Contracts"/"results"` and print the table.

    `main` returns `0` when every contract passes, `1` otherwise, and `130` on Ctrl+C. Run it with `/usr/bin/python3 -B -m Contracts.run`.

- [ ] **Step 1: Write the failing tests**

```python
def test_preflight_reports_signin_commands(self):
    with mock.patch.object(claude, "auth_status", side_effect=lambda p: {"loggedIn": p == self.plan_a}):
        problems = run.preflight({"a": self.plan_a, "b": self.plan_b})
    self.assertEqual(len(problems), 1)
    self.assertTrue(problems[0].startswith("Plan b isn't signed in. Run: CLAUDE_CONFIG_DIR="))
    self.assertTrue(problems[0].endswith("auth login --claudeai"))
def test_harness_exception_is_error_not_fail(self):
    with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=mock.Mock(side_effect=RuntimeError("boom")))):
        result = run.run_one("C1", self.ctx)
    self.assertEqual((result.status, result.notes), ("ERROR", "harness error: RuntimeError: boom"))
def test_contract_fail_is_fail(self):
    fail = report.ContractResult("C1", "FAIL", {"latency": 3.1})
    with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=lambda ctx: fail)):
        self.assertEqual(run.run_one("C1", self.ctx).status, "FAIL")
def test_runner_kills_servers_on_keyboard_interrupt(self):
    with self.signed_in(), mock.patch.object(run, "run_one", side_effect=KeyboardInterrupt), mock.patch.object(Tmux, "kill_server", autospec=True) as kill:
        self.assertEqual(run.main(["C1", "--root", str(self.root)]), 130)
    self.assertEqual({c.args[0].socket for c in kill.call_args_list[-2:]}, {"relay-contracts", "relay-contracts-bg"})
def test_runner_clears_previous_server(self):
    calls = []
    with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True, side_effect=lambda t: calls.append("kill")), \
         mock.patch.object(run, "run_one", side_effect=lambda cid, ctx: calls.append("run") or report.ContractResult(cid, "PASS", {})):
        run.main(["C1", "--root", str(self.root)])
    self.assertEqual(calls[:3], ["kill", "kill", "run"])
def test_write_results_merges_by_id(self):
    report.write_results([report.ContractResult("C1", "PASS", {})], "9.9.9", self.out)
    report.write_results([report.ContractResult("C2", "FAIL", {})], "9.9.9", self.out)
    path = report.write_results([report.ContractResult("C1", "FAIL", {})], "9.9.9", self.out)
    data = json.loads(path.read_text())["results"]
    self.assertEqual({k: v["status"] for k, v in data.items()}, {"C1": "FAIL", "C2": "FAIL"})
```

`self.signed_in()` patches `claude.auth_status` to return `{"loggedIn": True}`. `self.ctx` is a `Context` over a temporary sandbox.

- [ ] **Step 2: Run them and confirm they fail**

Run: `/usr/bin/python3 -B -m unittest discover -s Tests -p 'test_contracts_runner.py' -v`
Expected: an import error for `Contracts.run`.

- [ ] **Step 3: Implement `claude.py`, `report.py` and `run.py`** with the interfaces above.

- [ ] **Step 4: Write `Contracts/README.md`.** It covers:
  - what the suite touches: only `~/.relay-contracts`, plus one LaunchAgent while C6 runs;
  - that it makes about fifteen short `haiku` turns per full run;
  - how to sign in each sandbox plan once (`--check` prints the exact commands);
  - how to run the suite (`/usr/bin/python3 -B -m Contracts.run`, add `--long` for C2's 10-minute hold);
  - where results go;
  - that `CLAUDE_CONFIG_DIR=<plan> claude auth logout` removes a sandbox sign-in.

- [ ] **Step 5: Run the tests and confirm they pass**

Run: `/usr/bin/python3 -B -m unittest discover -s Tests -p 'test_contracts_*.py' -v`
Expected: `OK` (26 tests across the four files).

- [ ] **Step 6: Commit**

```bash
git add Contracts/claude.py Contracts/report.py Contracts/run.py Contracts/README.md Tests/test_contracts_runner.py
git commit -m "Contracts: Claude helpers, results report and runner"
```

### How the contract tasks work

Tasks 6–9 run against the real Claude Code. In each one, the contract module *is* the test: its pass criteria come straight from the spec. Running it shows one of three things:
- `PASS`: the contract holds.
- `FAIL`: the contract doesn't hold. That is a valid finding. Keep the observed values, and pick the fallback from the spec's “If it fails” column in Task 10.
- `ERROR`: the harness is broken. Fix the harness and run again.

Every contract module:
- uses a new `uuid4` session ID;
- names its tmux window after the contract (`c1`, `c4`, …);
- reads `ctx.sandbox.events / f"{sid}.jsonl"`;
- runs in `ctx.sandbox.project`;
- waits 1 second after `SessionStart` before its first paste, because the input box draws after the hook.

### Task 6: Sign in the sandbox plans, then C1 prompt delivery and C3 live progress

**Files:**
- Create: `Contracts/c1_prompt_delivery.py`, `Contracts/c3_live_progress.py`
- Results: `Contracts/results/<version>.json`

**Interfaces:**
- Consumes: `Context`, `ContractResult`, `wait_for`/`count`, `Tmux.start/paste/enter/capture`, `plan_command`, `session_args`.
- Produces: `run(ctx: Context) -> ContractResult` in each module.

- [ ] **Step 1: Charles signs in the two sandbox plans.** This is his step: Claude must not do it.

Run: `cd ~/Developer/relay && /usr/bin/python3 -B -m Contracts.run --check`. It prints one `auth login --claudeai` command per plan. Charles runs each in Terminal, signing in plan `a` with his first Claude plan and plan `b` with his second.
Expected: running `--check` again prints `Ready`.

- [ ] **Step 2: Implement C1 in `c1_prompt_delivery.py`**

- `PROMPTS` has four entries:
  - `"Reply with the single word ALPHA."`
  - `"Line one\nLine two\nReply with the single word BETA."`
  - `"Ünïcödé ✓ — reply with the single word GAMMA."`
  - `"Reply with the single word DELTA. " + "x" * 10000`
- Start plan `a` with `session_args(sid, overlay, resume=False)` and wait for `SessionStart` (90 s).
- For each prompt:
  1. Note `t0`, then `paste` the prompt and press `enter`.
  2. Wait for `UserPromptSubmit` after `t0` (10 s), then for `Stop` (180 s).
  3. Record `latency = ups["t"] - t0`, `exact = ups["data"]["prompt"] == prompt` and `submits = count(events_file, "UserPromptSubmit", after=t0)`.
- **Passes when** (spec C1): “A prompt pasted into an idle session's tmux window fires `UserPromptSubmit` within 2 seconds with the same text, including long and multi-line prompts.” In code: every prompt has `exact`, `latency <= 2.0` and `submits == 1`.
- `observed` gets, per prompt: `chars`, `latency`, `exact`, `submits`, and `received_head` (the first 80 characters received). It also records whether the long prompt came through as a `[Pasted text` placeholder.
- If the first prompt's `UserPromptSubmit` never arrives, note `"first paste lost before the input box was ready"`. Relay Host must then learn to detect readiness.
- The spec's other C1 rule, “Nothing is pasted while a dialog is open”, is a rule for Relay Host itself. Phase 1 tests it.

- [ ] **Step 3: Implement C3 in `c3_live_progress.py`**

- `PROMPT = "Run these two Bash commands one after the other: echo relay-c3-one, then echo relay-c3-two. Then reply with the single word FINISHED."` The overlay's `Bash(echo:*)` rule lets both run without a prompt.
- After `SessionStart`, take `transcript_path` from its data. Start a thread that checks that file every 0.05 s and notes `(time, line)` for each new complete line.
- Paste the prompt and wait for `Stop` (180 s). Keep the thread running for 2 more seconds.
- Check the hooks after `t0`:
  - two `PreToolUse` and two `PostToolUse` records with `tool_name == "Bash"`, whose commands contain `relay-c3-one` and `relay-c3-two`;
  - `"FINISHED"` in `Stop`'s `last_assistant_message`.
- For each `PostToolUse`, find the first transcript line that contains its `tool_use_id`, or, if that ID is missing, its `relay-c3-…` marker. Then `lag = t_line - t_hook`.
- **Passes when** (spec C3): “Hooks cover each prompt, tool call and final reply, and transcript lines appear within about a second.” In code: all of the hook checks above hold, and `max(lags) <= 1.0`.
- `observed` gets `pre`, `post`, `final_reply`, `lags` and `transcript_lines`.

- [ ] **Step 4: Run both contracts**

Run: `/usr/bin/python3 -B -m Contracts.run C1 C3`
Expected: a table with C1 and C3 rows, each `PASS` or `FAIL`. If either says `ERROR`, fix the harness and run again.

- [ ] **Step 5: Commit**

```bash
git add Contracts/c1_prompt_delivery.py Contracts/c3_live_progress.py Contracts/results/
git commit -m "Contracts: C1 prompt delivery and C3 live progress, first results"
```

---

### Task 7: C2 approvals and questions

**Files:**
- Create: `Contracts/c2_approvals.py`
- Results: `Contracts/results/<version>.json`

**Interfaces:**
- Consumes: the Task 3 control files (`permission.json` with `mode` `hold`, `decision.json`, `answers.json` with `labels`), plus Tasks 4–5.
- Produces: `run(ctx: Context) -> ContractResult`, plus `HOLD_SHORT = 30`, `HOLD_LONG = 600` and `DIALOG_MARKERS = ("Do you want", "Yes, and don't ask again")`.

- [ ] **Step 1: Implement `c2_approvals.py`.** All three parts run in one session on plan `a`, with permission mode `default`, holding for `HOLD_LONG if ctx.long else HOLD_SHORT` seconds.

1. **Allow after a hold.**
   - Write `{"mode": "hold"}` to the session's permission file.
   - Prompt: `"Use the Bash tool to run exactly this command: touch relay-c2-allow.txt. Then reply with the single word DONE."`
   - Wait for `PermissionRequest` (120 s). Three seconds later, capture the pane as `pane_held`. Then sleep for the rest of the hold.
   - Write `{"behavior": "allow"}` to the decision file.
   - Wait for a `PostToolUse` whose command contains `relay-c2-allow` (60 s). Check that `project/relay-c2-allow.txt` exists, wait for `Stop`, and capture the pane as `pane_after`.
   - Record `ran_before_decision`: the number of `PostToolUse` records between the request and the decision.
2. **Deny.**
   - Prompt: `"Use the Bash tool to run exactly this command: touch relay-c2-deny.txt. Then reply with the single word DONE."`
   - On `PermissionRequest`, write `{"behavior": "deny", "message": "Charles denied this from the Relay app."}`.
   - Wait for `Stop`. Check that `relay-c2-deny.txt` doesn't exist and that no `PostToolUse` mentions `relay-c2-deny`.
3. **Question.**
   - Write `{"labels": ["Blue"]}` to the answers file.
   - Prompt: `"Use the AskUserQuestion tool to ask me exactly one question, 'Pick a color', with the options Red and Blue. Then reply with the color I picked, in capital letters."`
   - Wait for a `PreToolUse` with `tool_name == "AskUserQuestion"`, then for `Stop`. The question counts as answered when `"BLUE"` is in `last_assistant_message`.
4. **Plan approval**, in a second session on plan `a` started with permission mode `plan`.
   - Write `{"approve": true}` to that session's plan file, and `{"mode": "allow"}` to its permission file.
   - Prompt: `"Make a one-step plan to create a file named relay-c2-plan.txt containing ok, present it with ExitPlanMode, then carry it out."`
   - Wait for a `PreToolUse` with `tool_name == "ExitPlanMode"`, then for `Stop`. `plan_approved` is whether `project/relay-c2-plan.txt` exists.

**Passes when** (spec C2): “`PermissionRequest` can wait at least 10 minutes for your answer and apply allow or deny. Questions and plan approvals work through `PreToolUse` with the answers filled in. The terminal dialog clears once the hook answers.” In code, all of these hold:
- the hold lasted the full time, and `ran_before_decision == 0`;
- the allowed file exists and the denied file doesn't;
- the question was answered, and the plan was approved;
- no `DIALOG_MARKERS` text is in `pane_after`.

`observed` gets `held_seconds`, `ran_before_decision`, `dialog_visible_while_held` (from `pane_held`), `dialog_cleared`, `denied_ok`, `question_answered`, `plan_approved`, and the last 1,500 characters of `pane_held`, for a person to check.

- [ ] **Step 2: Run the short version**

Run: `/usr/bin/python3 -B -m Contracts.run C2`
Expected: `PASS` or `FAIL`, not `ERROR`. `held_seconds` should be 30.

- [ ] **Step 3: Run the long version, which is the one that decides the contract**

Run: `/usr/bin/python3 -B -m Contracts.run C2 --long`
Expected: `held_seconds` is 600, and the row shows `PASS` or `FAIL`.

- [ ] **Step 4: Commit**

```bash
git add Contracts/c2_approvals.py Contracts/results/
git commit -m "Contracts: C2 approvals and questions, results with a 10-minute hold"
```

---

### Task 8: C4 resume on another plan, with switch timing

**Files:**
- Create: `Contracts/c4_cross_plan_resume.py`
- Results: `Contracts/results/<version>.json`

**Interfaces:**
- Consumes: `make_plan`, `seed_trust`, `store(sb).portable_conflicts`, `Tmux.stop/respawn/capture`, and the `allow` permission mode.
- Produces: `run(ctx: Context) -> ContractResult`, plus `TRUST_MARKERS = ("Do you trust", "trust the files")`.

- [ ] **Step 1: Implement `c4_cross_plan_resume.py`.** The session uses permission mode `acceptEdits`. The session's permission file holds `{"mode": "allow"}`, so a request for a file outside the project doesn't stop the run.

1. **On plan `a`**, send three prompts:
   - P1: `"Remember this code word: PELICAN. Use the TodoWrite tool to add one todo, 'check the pelican'. Then create a file named c4.txt containing the text v1. Reply with the single word OK."`
   - P2: `f"Use the Edit tool to add the line 'relay-contract-c4' to the end of the file {plan_a / 'CLAUDE.md'}. Reply with the single word OK."`
   - Then paste `/model sonnet`, wait 3 s, paste `/model haiku`, wait 3 s. Both commands may write to the settings files.
2. **Check the links** with `links_after_writers = portable_conflicts(plan_a) == []`. Also check that `home/CLAUDE.md` contains `relay-contract-c4`, which shows the edit went through the link.
3. **Switch.**
   - Note the time, then `stop("c4")`. Record `stop_seconds`.
   - `seed_trust(plan_b, project)`.
   - `respawn("c4", plan_command(plan_b, session_args(sid, overlay, resume=True, permission_mode="acceptEdits")), project)`.
   - Wait for a `SessionStart` with `data["source"] == "resume"` (90 s). Record `ready_seconds`.
   - Set `no_trust_prompt` to whether no `TRUST_MARKERS` text appears in `capture`.
4. **On plan `b`**, send P4: `"What was the code word I gave you, and what todo do you have? Answer in the form WORD | TODO."` Wait for `Stop` and record `first_reply_seconds`. From its reply:
   - `remembered` is whether `"PELICAN"` is in `reply.upper()`;
   - `todo_kept` is whether both `"check"` and `"pelican"` are in `reply.lower()`.
5. **Compare** the two plans:
   - `rewind_points = (sb.home / "file-history" / sid).exists()`;
   - `links_after_resume` is true when both plans have no portable conflicts;
   - `connectors_match`: the sets of server names from `plan_command(plan, ["mcp", "list"])` are the same for both plans. Report names only.

**Passes when** (spec C4): “A session started on Plan A resumes on Plan B with its history, todos, plan files and rewind points. No trust prompt, the same MCP tools and claude.ai connectors present, and links unchanged after every Claude Code command that writes settings.” In code, all of these hold: `remembered`, `todo_kept`, `rewind_points`, `no_trust_prompt`, `source == "resume"`, `links_after_writers`, `links_after_resume` and `connectors_match`. Plan files share the `plans` link, so `links_after_resume` covers them.

`observed` gets every flag above, the three timings, which links broke (if any), and the connector names for each plan.

- [ ] **Step 2: Run it**

Run: `/usr/bin/python3 -B -m Contracts.run C4`
Expected: `PASS` or `FAIL`, not `ERROR`, with `stop_seconds`, `ready_seconds` and `first_reply_seconds` in the results file.

- [ ] **Step 3: Commit**

```bash
git add Contracts/c4_cross_plan_resume.py Contracts/results/
git commit -m "Contracts: C4 cross-plan resume and switch timing"
```

---

### Task 9: C5 usage signal and C6 sign-in from the background

**Files:**
- Create: `Contracts/c5_usage_signal.py`, `Contracts/c6_background_signin.py`, `Contracts/background_probe.py`
- Results: `Contracts/results/<version>.json`

**Interfaces:**
- Consumes: Tasks 2–5, and `BG_SOCKET`.
- Produces:
  - `run(ctx) -> ContractResult` in both contract modules;
  - `LABEL = "dev.relay.contracts"` and `PLIST = Path.home()/"Library/LaunchAgents/dev.relay.contracts.plist"` in `c6_background_signin.py`;
  - `background_probe.main(argv: list[str]) -> int`, which takes `--root PATH`.

- [ ] **Step 1: Implement C5 in `c5_usage_signal.py`**

- For each plan, `a` then `b`:
  1. Start a session and wait for `SessionStart`.
  2. Paste `"Reply with the single word PONG."` and wait for `Stop`.
  3. Wait for a `statusline` record whose `data` has `rate_limits` (30 s).
- For both windows, `five_hour` and `seven_day`, check that `used_percentage` is a number and `resets_at` is present.
- `observed`, per plan, records both windows. It also records `other_keys`: any keys under `rate_limits` besides those two, and any top-level status-line keys containing `extra` or `overage`, ignoring case. That is how Phase 0 “finds how Claude Code shows a plan that keeps going on extra usage or at lower priority”.
- **Passes when** (spec C5): “The status line's `rate_limits` appear for every plan type”. In code: both windows are complete for both plans.
- The other half of the spec's C5, “`StopFailure` reports `rate_limit` when a plan runs out”, can't be tested without using up a plan. Never trigger it on purpose. The note reads: `"StopFailure rate_limit: documented, not triggered; Phase 1 records every real one."`

- [ ] **Step 2: Implement `background_probe.py` and C6 in `c6_background_signin.py`**

- **`background_probe.main`** runs this for each plan, and always kills the `BG_SOCKET` server when it finishes:
  1. Write `root/bg/<plan>.auth.json` with only the `loggedIn`, `authMethod` and `loginExpiresAt` fields from `auth_status`.
  2. On `Tmux(BG_SOCKET)`, start a session, paste `"Reply with the single word BG."`, and wait for `Stop` (120 s).
  3. Write `root/bg/<plan>.result.json` as `{"stopped": bool, "reply_ok": "BG" in last_assistant_message, "credentials_file": (plan/".credentials.json").exists()}`.
  4. If something goes wrong, write `{"error": str}` instead.
- **C6 `run`**:
  1. Delete any old `bg/*.json`, and `launchctl bootout gui/<uid>/dev.relay.contracts`, ignoring errors.
  2. Write `PLIST` with `plistlib`:
     - `Label`: `dev.relay.contracts`
     - `ProgramArguments`: `["/usr/bin/python3", "-B", "-m", "Contracts.background_probe", "--root", str(sb.root)]`
     - `WorkingDirectory`: the repository
     - `LimitLoadToSessionType`: `Aqua`
     - `ProcessType`: `Interactive`
     - `RunAtLoad`: true, `KeepAlive`: false
     - `StandardOutPath` and `StandardErrorPath`: `root/bg/probe.log`
  3. Run `launchctl bootstrap gui/<uid> PLIST`, then wait up to 300 s for both result files.
  4. In a `finally`, run `bootout` and delete `PLIST`.
- **Passes when** (spec C6): “Sessions started by the LaunchAgent inside tmux read each plan's Keychain sign-in, and `claude auth status --json` reports `loginExpiresAt`.” In code, all of these hold for both plans: `loggedIn`, a non-null `loginExpiresAt`, `stopped`, `reply_ok`, and `credentials_file` false, which shows the Keychain was used rather than the plain-text fallback.
- `observed`, per plan, records those fields. Never record token values.

- [ ] **Step 3: Run both contracts**

Run: `/usr/bin/python3 -B -m Contracts.run C5 C6`
Expected: `PASS` or `FAIL` for each, not `ERROR`. Afterwards, `launchctl print gui/$(id -u)/dev.relay.contracts` reports that the service isn't found.

- [ ] **Step 4: Commit**

```bash
git add Contracts/c5_usage_signal.py Contracts/c6_background_signin.py Contracts/background_probe.py Contracts/results/
git commit -m "Contracts: C5 usage signal and C6 background sign-in"
```

---

### Task 10: Full run and findings

**Files:**
- Modify: `docs/superpowers/specs/2026-11-21-relay-host-design.html`, section 10's table
- Results: `Contracts/results/<version>.json`

- [ ] **Step 1: Run all six contracts with the long hold**

Run: `/usr/bin/python3 -B -m Contracts.run --long`
Expected: six rows, none `ERROR`, and the results file updated for the installed Claude Code version.

- [ ] **Step 2: Record the findings in the spec.**
  1. Add a column to section 10's table titled `Phase 0 result (Claude Code <version>)`. Each row says `PASS`, or `FAIL` followed by the fallback chosen from that row's “If it fails” column.
  2. Add the measured switch time from C4 (stop, ready and first reply) under the table.
  3. Add C5's `other_keys`, and the note that `StopFailure` hasn't been seen live yet.
  4. Republish the page to https://claude.ai/artifact/PSpfjpkSnLXG8GCzfZR1vE, passing it as `url`.

- [ ] **Step 3: Check the mini's memory if the mini is reachable**

Run: `ssh charless-mac-mini-m6 sysctl -n hw.memsize`
Expected: at least `34359738368` (32 GB). If the mini isn't reachable yet, list this as the first item of Phase 1's plan instead.

- [ ] **Step 4: Run every unit test once more**

Run: `/usr/bin/python3 -B -m unittest discover -s Tests`
Expected: `OK`, with the Task 1 count plus 26.

- [ ] **Step 5: Commit**

```bash
git add docs/superpowers/specs/2026-11-21-relay-host-design.html Contracts/results/
git commit -m "Phase 0: contract results and chosen fallbacks"
```

- [ ] **Step 6: Report to Charles.** For each contract, give its result and the fallback Phase 1 will use, plus the switch time. Phase 1's plan is written next, from these results.
