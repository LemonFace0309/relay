import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import sandbox


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.sb = sandbox.make_sandbox(self.tmp / "root")

    def test_make_sandbox_creates_layout(self):
        for p in (self.sb.home, self.sb.relay_home, self.sb.project, self.sb.events / "control"):
            self.assertTrue(p.is_dir())
        self.assertEqual((self.sb.home / "settings.json").read_text(), "{}")

    def test_sandbox_refuses_real_claude_home(self):
        for bad in (Path.home() / ".claude" / "x", Path.home() / "Library/Application Support/Claude Relay" / "x"):
            with self.assertRaises(sandbox.SandboxError):
                sandbox.make_sandbox(bad)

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
            self.assertIn(str(self.sb.events), command)
            self.assertIn("recorder.py", command)
        self.assertIs(data["autoContinueAtUsageLimit"], False)
        text = sandbox.write_overlay(self.sb).read_text()
        self.assertNotIn("/.claude/", text)
        self.assertNotIn("bypassPermissions", text)
        self.assertNotIn("dangerously", text)


if __name__ == "__main__":
    unittest.main()
