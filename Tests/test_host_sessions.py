import json
import os
from pathlib import Path
import shutil
import signal
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.claude import ENV_KEEP  # noqa: E402
from Host import HostError, overlay  # noqa: E402
from Host.db import HostDB, set_state  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.sessions import Sessions  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402

# What a session's environment may hold: Contracts.claude's short list and the four Relay sets. The rest are added
# by the fake itself, not Relay: macOS adds __CF_USER_TEXT_ENCODING, /usr/bin/python3 (Xcode's shim) adds the
# developer variables, and Python's locale coercion sets LC_CTYPE.
ALLOWED_ENV = set(ENV_KEEP) | {"TERM", "DISABLE_AUTOUPDATER", "CLAUDE_CONFIG_DIR", "RELAY_SESSION",
                               "__CF_USER_TEXT_ENCODING", "SDKROOT", "CPATH", "LIBRARY_PATH", "MANPATH", "LC_CTYPE"}


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class SessionsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        overlay.write_overlay(self.cfg)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        self.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans)
        self.sessions.settle = 0.2
        self.ingest = Ingest(self.db, self.cfg)
        self.project = self.cfg.test_tmp / "projects" / "gleam"
        self.project.mkdir(parents=True)

    def pump(self):
        self.ingest.poll()
        self.sessions.deliver()

    def wait(self, condition, message, timeout=15.0):
        def check():
            self.pump()
            return condition()
        return host_fakes.wait_until(check, timeout=timeout, interval=0.05, message=message)

    def state(self, sid):
        return self.db.get("sessions", sid)["state"]

    def wait_state(self, sid, state):
        self.wait(lambda: self.state(sid) == state, f"session never became {state} (it's {self.state(sid)})")

    def wait_prompt(self, prompt_id, status):
        self.wait(lambda: self.db.get("prompts", prompt_id)["status"] == status,
                  f"prompt {prompt_id} never became {status} (it's {self.db.get('prompts', prompt_id)['status']})")

    def states(self, sid):
        return [e["data"]["state"] for e in self.db.events_after(0, 10000)
                if e["session"] == sid and e["type"] == "session.state"]

    def test_create_runs_claude_under_the_plans_config_dir(self):
        sid = self.sessions.create(self.project, model="opus", permission_mode="acceptEdits")
        row = self.db.get("sessions", sid)
        self.assertEqual((row["plan"], row["cwd"], row["state"]), ("a", str(self.project.resolve()), "starting"))
        (call,) = host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"))
        self.assertEqual(call["argv"], ["--session-id", sid, "--settings", str(self.cfg.overlay),
                                        "--model", "opus", "--permission-mode", "acceptEdits"])
        self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        self.assertEqual(call["env"]["RELAY_SESSION"], sid)
        self.assertLessEqual(set(call["env"]), ALLOWED_ENV)  # a clean environment, no inherited sign-in
        self.assertEqual(Path(call["cwd"]).resolve(), self.project.resolve())
        self.assertEqual(row["pid"], call["pid"])
        self.assertTrue(row["pid_start"])
        self.wait_state(sid, "idle")
        (created,) = [e for e in self.db.events_after(0, 1000) if e["type"] == "session.created"]
        session = created["data"]["session"]
        self.assertEqual({k: session[k] for k in ("id", "plan", "project", "title", "state", "model",
                                                  "permissionMode")},
                         {"id": sid, "plan": "a", "project": "gleam", "title": None, "state": "starting",
                          "model": "opus", "permissionMode": "acceptEdits"})
        trusted = json.loads((self.cfg.plan_dir("a") / ".claude.json").read_text())["projects"]
        self.assertTrue(trusted[str(self.project.resolve())]["hasTrustDialogAccepted"])
        for bad in (dict(cwd=self.cfg.test_tmp / "missing"), dict(cwd=self.project, permission_mode="bypassPermissions"),
                    dict(cwd=self.project, plan="nope")):
            with self.subTest(bad=bad), self.assertRaises(HostError):
                self.sessions.create(**bad)

    def test_a_repeated_prompt_id_is_queued_once(self):
        sid = self.sessions.create(self.project)
        self.wait_state(sid, "idle")
        first = self.sessions.queue_prompt(sid, "p1", "Fix the lesson list")
        self.assertEqual(first, {"id": "p1", "status": "queued"})
        self.assertEqual(self.sessions.queue_prompt(sid, "p1", "Fix the lesson list"), first)
        self.assertEqual(len(self.db.rows("prompts")), 1)
        self.wait_prompt("p1", "delivered")
        self.assertEqual(self.sessions.queue_prompt(sid, "p1", "Fix the lesson list"),
                         {"id": "p1", "status": "delivered"})
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual([c["text"] for c in host_fakes.calls(self.cfg, "prompt")], ["Fix the lesson list"])
        statuses = [e["data"]["status"] for e in self.db.events_after(0, 10000)
                    if e["type"] == "prompt.status" and e["data"]["id"] == "p1"]
        self.assertEqual(statuses, ["queued", "sent", "delivered"])
        with self.assertRaises(HostError) as raised:
            self.sessions.queue_prompt("no-such-session", "p2", "hello")
        self.assertEqual(raised.exception.status, 404)

    def test_a_prompt_waits_for_idle(self):
        host_fakes.set_mode(self.cfg, hold_turn=True)
        sid = self.sessions.create(self.project)
        self.sessions.queue_prompt(sid, "p1", "first\nwith a second line")
        self.sessions.deliver()  # still starting: nothing is pasted yet
        self.assertEqual(self.db.get("prompts", "p1")["status"], "queued")
        self.wait_prompt("p1", "delivered")
        self.assertEqual(self.state(sid), "running")
        self.sessions.queue_prompt(sid, "p2", "second")
        for _ in range(15):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.db.get("prompts", "p2")["status"], "queued")  # never pasted into a running turn
        self.sessions.interrupt(sid)
        self.assertEqual(self.state(sid), "idle")
        self.wait_prompt("p2", "delivered")
        self.assertEqual([c["text"] for c in host_fakes.calls(self.cfg, "prompt")],
                         ["first\nwith a second line", "second"])
        self.assertTrue(host_fakes.calls(self.cfg, "escape"))

    def test_a_parked_session_starts_before_its_prompt(self):
        sid = self.sessions.create(self.project)
        self.wait_state(sid, "idle")
        self.assertTrue(self.sessions.stop(sid))
        self.assertEqual(self.state(sid), "parked")
        self.sessions.queue_prompt(sid, "p1", "wake up")
        self.wait_prompt("p1", "delivered")
        launches = [c["argv"][:2] for c in host_fakes.calls(self.cfg, "session")]
        self.assertEqual(launches, [["--session-id", sid], ["--resume", sid]])
        states = self.states(sid)
        parked = states.index("parked")
        self.assertEqual(states[parked:parked + 4], ["parked", "starting", "idle", "running"])

    def test_stop_confirms_the_process_is_gone(self):
        sid = self.sessions.create(self.project)
        self.wait_state(sid, "idle")
        pid = self.db.get("sessions", sid)["pid"]
        self.assertTrue(self.sessions.stop(sid))
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        row = self.db.get("sessions", sid)
        self.assertEqual((row["pid"], row["state"]), (None, "parked"))
        # One conversation never has two programs: a session whose program runs can't be started again.
        other = self.sessions.create(self.project)
        self.wait_state(other, "idle")
        with self.assertRaises(HostError) as raised:
            self.sessions.resume(other)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(len(host_fakes.calls(self.cfg, "session")), 2)
        # A program that ignores SIGTERM is killed, and only then is the stop confirmed.
        host_fakes.set_mode(self.cfg, ignore_term=True)
        stubborn = self.sessions.create(self.project)
        self.wait_state(stubborn, "idle")
        stubborn_pid = self.db.get("sessions", stubborn)["pid"]
        self.assertTrue(self.sessions.stop(stubborn, timeout=1.0))
        with self.assertRaises(ProcessLookupError):
            os.kill(stubborn_pid, 0)

    def test_a_program_that_ends_is_parked_or_stopped(self):
        idle = self.sessions.create(self.project)
        self.wait_state(idle, "idle")
        host_fakes.set_mode(self.cfg, hold_turn=True)
        busy = self.sessions.create(self.project)
        self.wait_state(busy, "idle")
        self.sessions.queue_prompt(busy, "p1", "long job")
        self.wait_state(busy, "running")
        for sid in (idle, busy):
            os.kill(self.db.get("sessions", sid)["pid"], signal.SIGKILL)
        host_fakes.wait_until(lambda: not self.tmux.alive(idle) and not self.tmux.alive(busy))
        self.sessions.reap()
        self.assertEqual((self.state(idle), self.state(busy)), ("parked", "stopped"))
        notices = [e["data"] for e in self.db.events_after(0, 10000) if e["type"] == "notice" and e["session"] == busy]
        self.assertEqual(notices[-1]["level"], "warn")
        # Nothing is resent on its own: a stopped session waits for Resume, even with a prompt queued.
        self.sessions.queue_prompt(busy, "p2", "after the crash")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.state(busy), self.db.get("prompts", "p2")["status"]), ("stopped", "queued"))

    def test_a_lost_prompt_is_checked_against_the_transcript(self):
        self.sessions.confirm_seconds = 0.5
        host_fakes.set_mode(self.cfg, drop_prompts=True)  # it reaches the transcript, but no hook says so
        sid = self.sessions.create(self.project)
        self.wait_state(sid, "idle")
        self.sessions.queue_prompt(sid, "p1", "in the transcript")
        self.wait_prompt("p1", "delivered")
        host_fakes.set_mode(self.cfg, lose_prompts=True)  # it never arrives at all
        self.sessions.queue_prompt(sid, "p2", "never arrived")
        self.wait_prompt("p2", "failed")
        notices = [e["data"] for e in self.db.events_after(0, 10000) if e["type"] == "notice" and e["session"] == sid]
        self.assertEqual(notices[-1]["level"], "warn")
        self.assertEqual(len(host_fakes.calls(self.cfg, "lost")), 1)  # asked about, never pasted again

    def test_a_chat_a_server_runs_is_left_to_its_hooks(self):
        # Its program runs inside the Remote Control server, out of Relay's sight, so its hooks say whether it runs:
        # reaping leaves it alone, and Resume refuses it.
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / "chat-1.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.touch()
        now = time.time()
        self.db.upsert("sessions", {"id": "chat-1", "plan": "a", "cwd": str(self.project), "state": "running",
                                    "created": now, "updated": now, "transcript": str(transcript),
                                    "remote": "server"})
        self.assertEqual(self.sessions.reap(), [])
        self.assertEqual(self.state("chat-1"), "running")
        with self.assertRaises(HostError) as refused:
            self.sessions.resume("chat-1")
        self.assertEqual(refused.exception.status, 409)
        # Once its hooks say it ended, it comes back in a window of its own, in Remote Control under the plan.
        set_state(self.db, "chat-1", "stopped")
        self.sessions.resume("chat-1")
        (call,) = host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"))
        self.assertEqual(call["argv"], ["--resume", "chat-1", "--remote-control", "--permission-mode",
                                        "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        self.assertEqual((call["env"]["RELAY_SESSION"], call["env"]["CLAUDE_CONFIG_DIR"]),
                         ("chat-1", str(self.cfg.plan_dir("a"))))
        self.assertEqual(Path(call["cwd"]).resolve(), self.project.resolve())
        row = self.db.get("sessions", "chat-1")
        self.assertEqual((row["remote"], row["plan"]), ("window", "a"))
        self.wait_state("chat-1", "idle")  # its hooks come through the Remote Control settings
        self.assertIn("/remote-control is active", self.tmux.capture("chat-1"))


if __name__ == "__main__":
    unittest.main()
