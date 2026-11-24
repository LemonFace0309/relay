import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import events, recorder


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.ev = self.root / "events"
        (self.ev / "control").mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()

    def write(self, name, obj):
        (self.ev / "control" / name).write_text(json.dumps(obj))

    def request(self, tool, **tool_input):
        return {"session_id": "s", "hook_event_name": "PermissionRequest", "cwd": str(self.project),
                "tool_name": tool, "tool_input": tool_input}

    def behavior(self, data):
        return recorder.decide(self.ev, data)["hookSpecificOutput"]["decision"]

    def test_record_appends_one_line_per_event(self):
        recorder.record(self.ev, "hook", {"session_id": "s", "hook_event_name": "Stop"}, 1.0)
        recorder.record(self.ev, "statusline", {"session_id": "s"}, 2.0)
        lines = [json.loads(l) for l in (self.ev / "s.jsonl").read_text().splitlines()]
        self.assertEqual([(l["t"], l["event"]) for l in lines], [(1.0, "Stop"), (2.0, "statusline")])

    def test_control_files_are_per_session(self):
        self.write("s1.permission.json", {"mode": "allow"})
        inside = str(self.project / "a.txt")
        self.assertIsNone(recorder.decide(self.ev, {**self.request("Write", file_path=inside), "session_id": "s2"}))
        out = recorder.decide(self.ev, {**self.request("Write", file_path=inside), "session_id": "s1"})
        self.assertEqual(out["hookSpecificOutput"]["decision"]["behavior"], "allow")

    def test_allow_approves_file_tools_inside_the_sandbox_root(self):
        self.write("s.permission.json", {"mode": "allow"})
        (self.root / "home").mkdir()
        (self.root / "plan").mkdir()
        (self.root / "plan" / "CLAUDE.md").symlink_to(self.root / "home" / "CLAUDE.md")
        for data in (self.request("Write", file_path=str(self.project / "new.txt")),
                     self.request("Edit", file_path=str(self.root / "plan" / "CLAUDE.md")),
                     self.request("Read", file_path="relative.txt"),
                     self.request("Glob", pattern="**/*.md"),
                     self.request("NotebookEdit", notebook_path=str(self.project / "n.ipynb"))):
            with self.subTest(tool=data["tool_name"]):
                self.assertEqual(self.behavior(data), {"behavior": "allow"})

    def test_allow_denies_paths_outside_the_sandbox_root(self):
        self.write("s.permission.json", {"mode": "allow"})
        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        (self.project / "escape").symlink_to(outside, target_is_directory=True)
        for data in (self.request("Read", file_path=str(outside / "CLAUDE.md")),
                     self.request("Edit", file_path=str(self.project / "escape" / "settings.json")),
                     self.request("Write", file_path=str(self.project / ".." / ".." / "x")),
                     self.request("Grep", pattern="token", path=str(outside)),
                     self.request("Glob", pattern=str(outside) + "/**/*.json"),
                     self.request("Write", content="no path")):
            with self.subTest(data=data["tool_input"]):
                decision = self.behavior(data)
                self.assertEqual(decision["behavior"], "deny")
                self.assertTrue(decision["message"].startswith("Relay contracts:"))

    def test_scoped_allow_denies_writes_to_the_harness_control_folder(self):
        # A decision file written there would answer the session's own permission requests.
        self.write("s.permission.json", {"mode": "allow"})
        decision = self.behavior(self.request("Write", file_path=str(self.ev / "control" / "s.decision.json")))
        self.assertEqual(decision["behavior"], "deny")
        self.assertTrue(decision["message"].startswith("Relay contracts:"))

    def test_scoped_allow_denies_writes_to_the_overlay_and_home_settings(self):
        self.write("s.permission.json", {"mode": "allow"})
        (self.root / "home").mkdir()
        for data in (self.request("Edit", file_path=str(self.root / "overlay.json")),
                     self.request("Write", file_path=str(self.root / "home" / "settings.json")),
                     self.request("Write", file_path=str(self.root / "home" / "CLAUDE.md.bak")),
                     self.request("MultiEdit", file_path=str(self.root / "relay" / "profiles" / "a" / "settings.json"))):
            with self.subTest(target=data["tool_input"]):
                self.assertEqual(self.behavior(data)["behavior"], "deny")

    def test_scoped_allow_lets_contracts_write_where_they_do(self):
        self.write("s.permission.json", {"mode": "allow"})
        (self.root / "home" / "plans").mkdir(parents=True)
        for data in (self.request("Write", file_path=str(self.project / "a.txt")),
                     self.request("Edit", file_path=str(self.root / "home" / "plans" / "p.md")),
                     self.request("Edit", file_path=str(self.root / "home" / "CLAUDE.md"))):
            with self.subTest(target=data["tool_input"]):
                self.assertEqual(self.behavior(data), {"behavior": "allow"})

    def test_scoped_allow_denies_a_glob_with_a_parent_segment(self):
        # A relative pattern is matched from the working directory, which alone is checked.
        self.write("s.permission.json", {"mode": "allow"})
        for pattern in ("project/../../*", "../*.json", str(self.project) + "/../../x/*"):
            with self.subTest(pattern=pattern):
                self.assertEqual(self.behavior(self.request("Glob", pattern=pattern))["behavior"], "deny")
        self.assertEqual(self.behavior(self.request("Glob", pattern="**/*.md")), {"behavior": "allow"})

    def test_scoped_allow_denies_writes_to_the_projects_claude_settings(self):
        # The project is trusted, so later sessions would load rules written there.
        self.write("s.permission.json", {"mode": "allow"})
        for data in (self.request("Write", file_path=str(self.project / ".claude" / "settings.local.json")),
                     self.request("Edit", file_path=str(self.project / ".mcp.json")),
                     self.request("Write", file_path=str(self.project / "sub" / ".claude" / "settings.json"))):
            with self.subTest(target=data["tool_input"]):
                self.assertEqual(self.behavior(data)["behavior"], "deny")
        self.assertEqual(self.behavior(self.request("Write", file_path=str(self.project / "notes" / "claude.txt"))),
                         {"behavior": "allow"})

    def test_scoped_allow_still_reads_the_whole_sandbox(self):
        self.write("s.permission.json", {"mode": "allow"})
        self.assertEqual(self.behavior(self.request("Read", file_path=str(self.root / "overlay.json"))),
                         {"behavior": "allow"})

    def test_allow_denies_bash_unless_on_the_sessions_list(self):
        self.write("s.permission.json", {"mode": "allow", "bash": ["touch relay-ok.txt"]})
        self.assertEqual(self.behavior(self.request("Bash", command="touch relay-ok.txt")), {"behavior": "allow"})
        for command in ("touch relay-ok.txt; rm -rf ~", "rm -rf ~/.claude", ""):
            with self.subTest(command=command):
                self.assertEqual(self.behavior(self.request("Bash", command=command))["behavior"], "deny")
        self.write("s.permission.json", {"mode": "allow"})
        self.assertEqual(self.behavior(self.request("Bash", command="touch relay-ok.txt"))["behavior"], "deny")

    def test_allow_denies_other_tools(self):
        self.write("s.permission.json", {"mode": "allow", "bash": []})
        for tool in ("ExitPlanMode", "AskUserQuestion", "WebFetch", "mcp__x__y"):
            with self.subTest(tool=tool):
                self.assertEqual(self.behavior(self.request(tool, url="https://example.com"))["behavior"], "deny")

    def test_main_records_each_permission_decision(self):
        self.write("s.permission.json", {"mode": "allow", "bash": []})
        out = io.StringIO()
        data = self.request("Bash", command="ls")
        recorder.main(["hook", "--events", str(self.ev)], io.StringIO(json.dumps(data)), out, now=lambda: 5.0)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["decision"]["behavior"], "deny")
        requests = events.permission_requests(self.ev / "s.jsonl")
        self.assertEqual(len(requests), 1)
        self.assertEqual((requests[0]["tool"], requests[0]["target"], requests[0]["decision"]), ("Bash", "ls", "deny"))
        self.assertTrue(requests[0]["message"].startswith("Relay contracts:"))

    def test_hold_waits_for_decision(self):
        self.write("s.permission.json", {"mode": "hold"})
        threading.Timer(0.3, self.write, ("s.decision.json", {"behavior": "deny", "message": "no"})).start()
        start = time.time()
        out = recorder.decide(self.ev, {"session_id": "s", "hook_event_name": "PermissionRequest"}, poll=0.05)
        self.assertGreaterEqual(time.time() - start, 0.3)
        self.assertEqual(out["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "no"})

    def test_decision_file_is_used_once(self):
        self.write("s.permission.json", {"mode": "hold"})
        self.write("s.decision.json", {"behavior": "allow"})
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

    def test_main_logs_swallowed_errors(self):
        with mock.patch.object(recorder, "record", side_effect=RuntimeError("boom")):
            rc = recorder.main(["hook", "--events", str(self.ev)], io.StringIO("{\"session_id\": \"s\"}"), io.StringIO())
        self.assertEqual(rc, 0)
        log = (self.ev / "recorder-errors.log").read_text()
        self.assertIn("RuntimeError", log)
        self.assertIn("boom", log)

    def test_main_reports_parse_errors_on_stderr(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            rc = recorder.main([], io.StringIO("{}"), io.StringIO())
        self.assertEqual(rc, 0)
        self.assertIn("IndexError", buf.getvalue())

    def test_statusline_prints_one_line(self):
        out = io.StringIO()
        recorder.main(["statusline", "--events", str(self.ev)], io.StringIO(json.dumps({"session_id": "s", "model": {"display_name": "Haiku"}})), out)
        self.assertEqual(out.getvalue(), "relay-contracts · Haiku\n")


if __name__ == "__main__":
    unittest.main()
