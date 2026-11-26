import json
import os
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
from Contracts.recorder import permission_output, plan_output, question_output  # noqa: E402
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

    def wait_until(self, condition, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.02)
        self.fail("condition never became true")

    def request_file(self):
        def found():
            files = sorted((self.root / "requests").glob("*.json"))
            return files[0] if files else None
        path = self.wait_until(found)
        return path.stem, json.loads(path.read_text())

    def decide(self, rid, decision):
        control = self.root / "control"
        control.mkdir(parents=True, exist_ok=True)
        tmp = control / f".{rid}.tmp"
        tmp.write_text(json.dumps(decision))
        os.replace(tmp, control / f"{rid}.decision.json")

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

    def test_a_permission_request_waits_for_its_decision(self):
        proc = self.start("hook", PERMISSION)
        rid, request = self.request_file()
        self.assertTrue(rid.startswith("relay-1-"))
        self.assertEqual((request["id"], request["session"], request["kind"], request["tool"], request["input"]),
                         (rid, "relay-1", "permission", "Bash", BASH))
        record = self.wait_until(lambda: self.spool())[0]
        self.assertEqual((record["event"], record["request"]), ("PermissionRequest", rid))
        time.sleep(0.5)
        self.assertIsNone(proc.poll(), "the hook must hold the request open")
        self.decide(rid, {"behavior": "deny", "message": "Charles denied this from the Relay app."})
        code, out, _ = self.finish(proc)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), permission_output("deny", "Charles denied this from the Relay app."))
        self.assertFalse((self.root / "control" / f"{rid}.decision.json").exists())

    def test_an_unanswered_request_returns_nothing(self):
        code, out, err, took = self.run_hook("hook", PERMISSION, "--hold", "0.6")
        self.assertEqual((code, out, err), (0, "", ""))  # nothing, so Claude Code shows its own dialog
        self.assertGreaterEqual(took, 0.6)
        records = self.spool()
        self.assertEqual([r["event"] for r in records], ["PermissionRequest", "relay.request_expired"])
        self.assertEqual(records[1]["data"]["request"], records[0]["request"])
        # A request the host closed (it was answered in the terminal) ends the wait early, also with nothing.
        proc = self.start("hook", dict(PERMISSION, tool_input={"command": "ls"}))
        rid = self.wait_until(lambda: [r for r in self.spool() if r.get("request") != records[0]["request"]
                                       and r.get("request")])[0]["request"]
        (self.root / "control").mkdir(parents=True, exist_ok=True)
        (self.root / "control" / f"{rid}.cancel").touch()
        self.assertEqual(self.finish(proc)[:2], (0, ""))

    def test_a_question_returns_the_answers(self):
        proc = self.start("hook", QUESTION)
        rid, request = self.request_file()
        self.assertEqual((rid, request["kind"]), ("relay-1-toolu_013JhGhopjWvStrPwppthvcL", "question"))
        self.decide(rid, {"answers": ["Blue"]})
        self.assertEqual(json.loads(self.finish(proc)[1]), question_output(QUESTION_INPUT, ["Blue"]))
        for decision, expected in (({"behavior": "allow"}, plan_output(PLAN["tool_input"])),
                                   ({"behavior": "deny", "message": "Not yet."},
                                    {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                            "permissionDecision": "deny",
                                                            "permissionDecisionReason": "Not yet."}})):
            with self.subTest(decision=decision):
                for old in (self.root / "requests").glob("*.json"):
                    old.unlink()
                proc = self.start("hook", PLAN)
                rid, request = self.request_file()
                self.assertEqual(request["kind"], "plan")
                self.decide(rid, decision)
                self.assertEqual(json.loads(self.finish(proc)[1]), expected)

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


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = config.HostConfig(self.tmp / "Claude Relay dev")  # a space, as in Application Support

    def test_overlay_hooks_every_event(self):
        path = overlay.write_overlay(self.cfg)
        self.assertEqual(path, self.cfg.overlay)
        data = json.loads(path.read_text())
        self.assertEqual(set(data["hooks"]), {
            "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse",
            "PostToolUseFailure", "Notification", "Stop", "StopFailure", "SubagentStop", "PreCompact",
            "SessionEnd"})
        for event, groups in data["hooks"].items():
            with self.subTest(event=event):
                (group,) = groups
                (hook,) = group["hooks"]
                self.assertEqual(shlex.split(hook["command"]),
                                 ["/usr/bin/python3", "-I", str(HOOK), "hook", "--root", str(self.cfg.host),
                                  "--hold", "1500"])
                self.assertEqual(group.get("matcher"), "*" if "Tool" in event or event == "PermissionRequest"
                                 else None)
                if event in ("PreToolUse", "PermissionRequest"):
                    self.assertGreater(hook["timeout"], self.cfg.hold_seconds)
        self.assertEqual(shlex.split(data["statusLine"]["command"]),
                         ["/usr/bin/python3", "-I", str(HOOK), "statusline", "--root", str(self.cfg.host)])
        self.assertNotIn("autoContinueAtUsageLimit", data)  # Claude Code's default: a chat a limit stopped carries on
        # The command runs as Claude Code runs it, through a shell, even with a space in the path.
        command = data["hooks"]["Stop"][0]["hooks"][0]["command"]
        result = subprocess.run(command, shell=True, input=json.dumps(STOP), text=True, capture_output=True,
                                env={"PATH": "/usr/bin:/bin"}, timeout=10)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        spooled = (self.cfg.spool / f"{CLAUDE_SESSION}.jsonl").read_text()
        self.assertEqual(json.loads(spooled)["event"], "Stop")


if __name__ == "__main__":
    unittest.main()
