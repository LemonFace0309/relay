import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host import config, overlay  # noqa: E402

HOOK = ROOT / "Host" / "hook.py"
CLAUDE_SESSION = "2cd7da72-3857-44a0-8900-6826c9ce6178"
COMMON = {"session_id": CLAUDE_SESSION, "cwd": "/Users/charles/.relay-contracts/project",
          "transcript_path": "/Users/charles/.relay-contracts/relay/profiles/a/projects/p/" + CLAUDE_SESSION + ".jsonl",
          "prompt_id": "1d70a384-449f-4f6e-843d-4188df57351c", "permission_mode": "default"}
# Shapes recorded from Claude Code 2.1.330 (~/.relay-contracts/events).
STOP = dict(COMMON, hook_event_name="Stop", stop_hook_active=False, last_assistant_message="DONE",
            background_tasks=[], session_crons=[])
BASH = {"command": "touch relay-c2-allow.txt", "description": "Create empty file relay-c2-allow.txt"}
PRE_BASH = dict(COMMON, hook_event_name="PreToolUse", tool_name="Bash", tool_input=BASH,
                tool_use_id="toolu_01J2taVBbbYdByw4pgUc7ZYQ")
PERMISSION = dict(COMMON, hook_event_name="PermissionRequest", tool_name="Bash", tool_input=BASH,
                  permission_suggestions=[{"type": "setMode", "mode": "acceptEdits", "destination": "session"}])
QUESTION_INPUT = {"questions": [{"question": "Pick a color", "header": "Color", "multiSelect": False,
                                 "options": [{"label": "Red", "description": "Choose red"},
                                             {"label": "Blue", "description": "Choose blue"}]}]}
QUESTION = dict(COMMON, hook_event_name="PreToolUse", tool_name="AskUserQuestion", tool_input=QUESTION_INPUT,
                tool_use_id="toolu_013JhGhopjWvStrPwppthvcL")
PLAN = dict(COMMON, hook_event_name="PreToolUse", tool_name="ExitPlanMode",
            tool_input={"plan": "# Plan: create relay-c2-plan.txt\n\n1. Write ok to it."},
            tool_use_id="toolu_01PLAN")


class HookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "host"  # not created: the hook must work before the daemon ever ran
        self.plan_dir = str(self.tmp / "relay" / "profiles" / "a")
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": self.plan_dir,
                    "RELAY_SESSION": "relay-1"}

    def start(self, mode, payload, *extra, env=None):
        proc = subprocess.Popen(["/usr/bin/python3", "-I", str(HOOK), mode, "--root", str(self.root), *extra],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=self.env if env is None else env)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.stdin.write(payload if isinstance(payload, str) else json.dumps(payload))
        proc.stdin.close()
        return proc

    def finish(self, proc, timeout=10):
        out = proc.stdout.read()
        err = proc.stderr.read()
        proc.wait(timeout)
        proc.stdout.close()
        proc.stderr.close()
        return proc.returncode, out, err

    def run_hook(self, mode, payload, *extra, env=None):
        began = time.monotonic()
        code, out, err = self.finish(self.start(mode, payload, *extra, env=env))
        return code, out, err, time.monotonic() - began

    def spool(self, name="relay-1"):
        path = self.root / "spool" / f"{name}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_hook_appends_to_the_sessions_spool_and_returns(self):
        for payload in (STOP, PRE_BASH):
            code, out, err, took = self.run_hook("hook", payload)
            self.assertEqual((code, out, err), (0, "", ""))
            self.assertLess(took, 3.0)
        records = self.spool()
        self.assertEqual([r["event"] for r in records], ["Stop", "PreToolUse"])
        self.assertEqual(records[0]["data"], STOP)
        self.assertEqual((records[0]["config"], records[0]["relay"]), (self.plan_dir, "relay-1"))
        self.assertIsInstance(records[0]["t"], float)
        self.assertNotIn("request", records[1])
        # Without Relay's own session variable, the spool is named after Claude's session.
        env = {k: v for k, v in self.env.items() if k != "RELAY_SESSION"}
        self.run_hook("hook", STOP, env=env)
        self.assertEqual(self.spool(CLAUDE_SESSION)[0]["relay"], None)

    def test_an_approval_or_a_question_never_waits(self):   # C1 (hunt 2B)
        # A program an earlier Relay started still runs that Relay's overlay, whose hooks asked for each approval and
        # question to be held for 25 minutes, for a screen that no longer answers. The hook spools it and returns at
        # once with nothing to say, so Claude Code asks in its own dialog, in Claude's apps and the terminal.
        for payload in (PERMISSION, QUESTION, PLAN):
            with self.subTest(event=payload.get("tool_name")):
                done = subprocess.run(["/usr/bin/python3", "-I", str(HOOK), "hook", "--root", str(self.root),
                                       "--hold", "1500"], input=json.dumps(payload), capture_output=True, text=True,
                                      env=self.env, timeout=5)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertEqual([r["event"] for r in self.spool()], ["PermissionRequest", "PreToolUse", "PreToolUse"])
        self.assertFalse(any("request" in r for r in self.spool()))
        self.assertFalse((self.root / "requests").exists())

    def test_statusline_records_rate_limits_and_prints_a_line(self):
        limits = {"five_hour": {"used_percentage": 12, "resets_at": 1764030000},
                  "seven_day": {"used_percentage": 78, "resets_at": 1764290000}}
        payload = dict(COMMON, model={"id": "claude-opus-5-5", "display_name": "Opus 5.5"}, rate_limits=limits,
                       session_name="Fix the lesson list", workspace={"current_dir": "/x"})
        code, out, err, _ = self.run_hook("statusline", payload)
        self.assertEqual((code, out, err), (0, "Opus 5.5 · 5h 12% · 7d 78%\n", ""))
        record = self.spool()[0]
        self.assertEqual(record["event"], "statusline")
        self.assertEqual(record["data"]["rate_limits"], limits)
        self.assertEqual(record["data"]["session_name"], "Fix the lesson list")
        self.assertEqual(record["config"], self.plan_dir)
        # Claude Code 2.1.330 can report one window, or none before the first reply.
        one = dict(payload, model={"display_name": "Haiku 5.5"},
                   rate_limits={"seven_day": {"used_percentage": 81, "resets_at": 1795773600}})
        self.assertEqual(self.run_hook("statusline", one)[1], "Haiku 5.5 · 7d 81%\n")
        self.assertEqual(self.run_hook("statusline", dict(one, rate_limits=None))[1], "Haiku 5.5\n")

    def test_the_hook_never_fails_claude(self):
        code, out, err, _ = self.run_hook("hook", "this is not json")
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(self.spool()[0]["data"], {"raw": "this is not json"})


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = config.HostConfig(self.tmp / "Claude Relay dev")  # a space, as in Application Support

    def test_the_hook_runs_as_claude_code_runs_it(self):
        self.assertTrue(overlay.write_hook(self.cfg))  # Relay's own copy, which Relay Host writes as it starts
        self.assertEqual((self.cfg.host / "hook.py").read_bytes(), HOOK.read_bytes())
        copy = str(self.cfg.host / "hook.py")
        data = overlay.rc_settings(self.cfg)
        self.assertEqual(data["statusLine"]["command"], shlex.join(
            ["/usr/bin/python3", "-I", copy, "statusline", "--root", str(self.cfg.host)]) + "; exit 0")
        # The command runs through a shell, as Claude Code runs it, even with a space in the path.
        command = data["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertEqual(command, shlex.join(["/usr/bin/python3", "-I", copy, "hook", "--root",
                                              str(self.cfg.host)]) + "; exit 0")
        result = subprocess.run(command, shell=True, input=json.dumps(STOP), text=True, capture_output=True,
                                env={"PATH": "/usr/bin:/bin"}, timeout=10)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        spooled = (self.cfg.spool / f"{CLAUDE_SESSION}.jsonl").read_text()
        self.assertEqual(json.loads(spooled)["event"], "Stop")


if __name__ == "__main__":
    unittest.main()
