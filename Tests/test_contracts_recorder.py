import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import recorder


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.ev = Path(tempfile.mkdtemp()) / "events"
        (self.ev / "control").mkdir(parents=True)

    def write(self, name, obj):
        (self.ev / "control" / name).write_text(json.dumps(obj))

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
