import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from storage import Store, atomic_json
from supervisor import TurnState, transcript_ready, verify_subscription_settings

SOURCE = Path(__file__).resolve().parents[1]


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.original = self.root / "original"
        self.original.mkdir()
        self.store = Store(self.root / "relay", self.original)
        self.store.initialize()
        self.store.prepare_profile("b")
        accounts = [{"id": "a", "label": "First", "configDir": str(self.original), "isDefault": True,
                     "loggedIn": True}, {"id": "b", "label": "Second", "configDir": str(self.store.profiles / "b"),
                     "loggedIn": True}]
        self.store.mutate(lambda s: s.update(accounts=accounts, preferredAccountId="a"))
        self.fake = SOURCE / "Tests/fake_claude.py"
        self.fake.chmod(0o755)
        self.log = self.root / "launches.jsonl"
        self.process = None
        self.master = None
        self.output = b""
        self.terminals = []

    def tearDown(self):
        for process, master in self.terminals:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            os.close(master)
        self.terminals.clear()
        self.temp.cleanup()

    def start(self, scenario, extra=None):
        self.process, self.master = self.start_terminal(scenario, extra)

    def start_terminal(self, scenario, extra=None):
        master, slave = pty.openpty()
        env = dict(os.environ, RELAY_HOME=str(self.store.root), RELAY_DEFAULT_CONFIG=str(self.original),
                   RELAY_CLAUDE_BIN=str(self.fake), FAKE_LOG=str(self.log), FAKE_SCENARIO=scenario,
                   ANTHROPIC_API_KEY="must-not-reach-subscription-child")
        process = subprocess.Popen([sys.executable, str(SOURCE / "Engine/relay.py"), "run"] + (extra or []),
            env=env, cwd=str(self.root), stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        self.terminals.append((process, master))
        return process, master

    def wait_for(self, condition, timeout=9):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.master], [], [], 0.05)
            if ready:
                try:
                    self.output += os.read(self.master, 65536)
                except OSError:
                    pass
            if condition():
                return
        self.fail("Condition timed out. Terminal: " + self.output.decode(errors="replace")[-1000:])

    def launches(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def run_data(self):
        files = list(self.store.runs.glob("*.json"))
        return json.loads(files[0].read_text()) if files else {}

    def test_real_pty_switch_keeps_uuid_cwd_permissions_and_removes_api_key(self):
        self.start("switch", ["--model", "sonnet", "the original prompt"])
        self.wait_for(lambda: self.process.poll() is not None)
        self.assertEqual(self.process.returncode, 0)
        calls = self.launches()
        self.assertEqual([c["account"] for c in calls], ["a", "b"])
        self.assertEqual(calls[0]["session"], calls[1]["session"])
        self.assertEqual(calls[0]["cwd"], calls[1]["cwd"])
        self.assertNotIn("the original prompt", calls[1]["args"])
        self.assertIn("plan", calls[1]["args"])
        self.assertTrue(all(not c["apiKeyPresent"] for c in calls))
        self.assertEqual(self.run_data()["switchCount"], 1)

    def test_input_typed_while_source_closes_reaches_only_the_destination(self):
        self.start("handoff-input")
        self.wait_for(lambda: b"CLOSING_SOURCE" in self.output)
        self.assertEqual(len(self.launches()), 1)
        self.assertIsNone(self.process.poll())
        os.write(self.master, b"keep this queued input\n")
        self.wait_for(lambda: self.process.poll() is not None)
        received = json.loads((self.root / "input.json").read_text())
        self.assertEqual(received["account"], "b")
        self.assertEqual(received["text"], "keep this queued input\n")
        self.assertEqual(self.process.returncode, 0)
        self.assertEqual([call["account"] for call in self.launches()], ["a", "b"])

    def test_startup_trust_input_is_forwarded_before_session_start(self):
        self.start("startup-input")
        self.wait_for(lambda: b"TRUST_REQUIRED" in self.output)
        os.write(self.master, b"trust this workspace\n")
        self.wait_for(lambda: self.process.poll() is not None)
        received = json.loads((self.root / "input.json").read_text())
        self.assertTrue(received["beforeSessionStart"])
        self.assertEqual(received["text"], "trust this workspace\n")
        self.assertEqual(self.process.returncode, 0)
        self.assertEqual(len(self.launches()), 1)

    def test_new_work_during_auth_refresh_cancels_the_handoff(self):
        self.start("auth-race", ["--remote-control"])
        self.wait_for(lambda: b"WORK_RESTARTED" in self.output)
        self.wait_for(lambda: (self.root / "auth-check-completed").exists())
        time.sleep(0.8)
        self.assertIsNone(self.process.poll())
        self.assertEqual(len(self.launches()), 1)

    def test_completed_exhausted_turn_switches_to_idle_without_continuation_prompt(self):
        self.start("idle-boundary", ["the completed request"])
        self.wait_for(lambda: b"IDLE_DESTINATION" in self.output)
        calls = self.launches()
        self.assertEqual([call["account"] for call in calls], ["a", "b"])
        self.assertEqual(calls[0]["session"], calls[1]["session"])
        self.assertNotIn("the completed request", calls[1]["args"])
        self.assertFalse(any("Continue from where" in arg for arg in calls[1]["args"]))
        self.assertIsNone(self.process.poll())
        current = self.run_data()
        events = self.store.events / current["id"] / (current["generation"] + ".jsonl")
        self.assertEqual([json.loads(line)["event"] for line in events.read_text().splitlines()], ["SessionStart"])
        os.write(self.master, b"exit\n")
        self.wait_for(lambda: self.process.poll() is not None)
        self.assertEqual(self.process.returncode, 0)

    def test_session_lock_blocks_second_terminal_then_releases_on_owner_exit(self):
        session = str(uuid.uuid4())
        self.start("active", ["--session-id", session])
        self.wait_for(lambda: bool(self.run_data().get("message")))
        owner = self.process
        contender, contender_master = self.start_terminal("text", ["--resume", session])
        contender_output = bytearray()
        def contender_closed():
            ready, _, _ = select.select([contender_master], [], [], 0)
            if ready:
                try:
                    contender_output.extend(os.read(contender_master, 65536))
                except OSError:
                    pass
            return contender.poll() is not None
        self.wait_for(contender_closed)
        self.assertEqual(contender.returncode, 1)
        self.assertIn(b"already open in Relay", contender_output)
        self.assertIsNone(owner.poll())
        self.assertEqual(len(self.launches()), 1)

        owner.terminate()
        self.wait_for(lambda: owner.poll() is not None)
        self.start("text", ["--resume", session])
        self.wait_for(lambda: self.process.poll() is not None)
        self.assertEqual(self.process.returncode, 0)
        self.assertEqual([call["session"] for call in self.launches()], [session, session])

    def test_both_exhausted_never_loop_and_keep_second_terminal_open(self):
        self.start("both")
        self.wait_for(lambda: "No other account" in self.run_data().get("message", ""))
        time.sleep(0.4)
        self.assertIsNone(self.process.poll())
        self.assertEqual(len(self.launches()), 2)

    def test_subagent_errors_assistant_prose_and_auth_errors_never_switch(self):
        for scenario in ["subagent", "auth", "text"]:
            with self.subTest(scenario=scenario):
                try:
                    self.start(scenario)
                    self.wait_for(lambda: b"WAITING" in self.output or self.process.poll() is not None)
                    time.sleep(0.6)
                    self.assertEqual(len(self.launches()), 1)
                finally:
                    self.tearDown()
                    self.setUp()

    def test_active_tool_background_job_and_unsaved_transcript_block_handoff(self):
        for scenario in ["active", "background", "unsaved"]:
            with self.subTest(scenario=scenario):
                self.start(scenario)
                self.wait_for(lambda: bool(self.run_data().get("message")))
                self.assertEqual(len(self.launches()), 1)
                self.assertIsNone(self.process.poll())
                self.tearDown()
                self.setUp()

    def test_automatic_off_keeps_original_session_open(self):
        self.store.mutate(lambda s: s.update(automaticSwitching=False))
        self.start("switch")
        self.wait_for(lambda: self.run_data().get("message") == "Automatic switching is off.")
        self.assertEqual(len(self.launches()), 1)
        self.assertIsNone(self.process.poll())

    def test_hook_does_not_persist_prompt_or_tool_contents(self):
        self.start("switch")
        self.wait_for(lambda: self.process.poll() is not None)
        contents = "".join(p.read_text() for p in self.store.events.rglob("*.jsonl"))
        self.assertNotIn("secret prompt", contents)
        self.assertNotIn("tool_input", contents)

    def test_child_agent_cannot_reassign_parent_session(self):
        turn = TurnState()
        run = {"sessionId": "parent"}
        turn.apply({"event": "StopFailure", "agentId": "child", "sessionId": "child-session", "error": "rate_limit"}, run, set())
        self.assertIsNone(turn.failure)
        self.assertEqual(run["sessionId"], "parent")
        turn.apply({"event": "SessionStart", "agentId": "child", "sessionId": "different", "cwd": "/wrong"}, run, set())
        self.assertEqual(run["sessionId"], "parent")

    def test_final_main_event_preserves_current_cwd_and_plan_mode(self):
        turn = TurnState()
        run = {"sessionId": "main", "cwd": "/old", "permissionMode": "acceptEdits"}
        turn.apply({"event": "StopFailure", "sessionId": "main", "cwd": "/new", "permissionMode": "plan",
                    "error": "rate_limit"}, run, set())
        self.assertEqual(run["cwd"], "/new")
        self.assertEqual(run["permissionMode"], "plan")

    def test_api_settings_cannot_override_subscription_routing(self):
        from storage import RelayError
        for settings in [{"env": {"ANTHROPIC_API_KEY": "test"}}, {"apiKeyHelper": "echo test"},
                         {"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}},
                         {"env": {"ANTHROPIC_PROFILE": "console-profile"}}]:
            with self.subTest(settings=settings), self.assertRaises(RelayError):
                verify_subscription_settings(settings)

    def test_old_prompt_with_recent_mtime_cannot_pass_transcript_barrier(self):
        session = "4f8b70f2-d72f-489c-b3c7-870650b716bc"
        path = self.original / "projects" / "test" / (session + ".jsonl")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"sessionId": session, "promptId": str(uuid.uuid4()),
                                  "type": "user", "message": {"content": "previous"}}) + "\n")
        run = {"sessionId": session, "transcriptPath": str(path), "lastPromptAt": time.time(),
               "promptId": str(uuid.uuid4())}
        self.assertFalse(transcript_ready(self.store, run))

    def test_saved_pending_prompt_is_found_before_completed_tool_results(self):
        session = str(uuid.uuid4())
        prompt = str(uuid.uuid4())
        path = self.original / "projects" / "test" / (session + ".jsonl")
        path.parent.mkdir(parents=True)
        rows = [{"sessionId": session, "promptId": prompt, "type": "user", "message": {"content": "pending"}},
                {"sessionId": session, "type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "tool-1", "name": "Read", "input": {}}]}},
                {"sessionId": session, "type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "tool-1", "content": "saved result"}]}}]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        run = {"sessionId": session, "transcriptPath": str(path), "lastPromptAt": time.time(),
               "promptId": prompt}
        self.assertTrue(transcript_ready(self.store, run))

    def test_repeated_text_does_not_make_previous_turn_a_saved_pending_prompt(self):
        from datetime import datetime, timezone
        session = str(uuid.uuid4())
        path = self.original / "projects" / "test" / (session + ".jsonl")
        path.parent.mkdir(parents=True)
        prompt_at = time.time()
        row = {"sessionId": session, "type": "user", "uuid": str(uuid.uuid4()),
               "promptId": str(uuid.uuid4()),
               "timestamp": datetime.fromtimestamp(prompt_at - 1, timezone.utc).isoformat(),
               "message": {"content": "continue"}}
        path.write_text(json.dumps(row) + "\n")
        run = {"sessionId": session, "transcriptPath": str(path), "lastPromptAt": prompt_at,
               "promptId": str(uuid.uuid4())}
        self.assertFalse(transcript_ready(self.store, run))

    def test_transcript_barrier_requires_prompt_ids_on_both_sides(self):
        session, prompt = str(uuid.uuid4()), str(uuid.uuid4())
        path = self.original / "projects" / "test" / (session + ".jsonl")
        path.parent.mkdir(parents=True)
        row = {"sessionId": session, "type": "user", "message": {"content": "pending"}}
        path.write_text(json.dumps(row) + "\n")
        run = {"sessionId": session, "transcriptPath": str(path), "lastPromptAt": time.time(), "promptId": prompt}
        self.assertFalse(transcript_ready(self.store, run))
        row["promptId"] = prompt
        path.write_text(json.dumps(row) + "\n")
        run.pop("promptId")
        self.assertFalse(transcript_ready(self.store, run))
        run["promptId"] = prompt
        self.assertTrue(transcript_ready(self.store, run))


if __name__ == "__main__":
    unittest.main()
