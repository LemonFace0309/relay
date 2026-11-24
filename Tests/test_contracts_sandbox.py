import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import sandbox


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sb = sandbox.make_sandbox(self.tmp / "root")

    def fake_home(self):
        """A stand-in home with its own Claude folders, so a guard regression can't write into the real ones."""
        home = self.tmp / "home"
        (home / ".claude").mkdir(parents=True)
        (home / "Library/Application Support/Claude Relay").mkdir(parents=True)
        (home / ".claude.json").write_text("{}")
        return home, mock.patch.object(Path, "home", return_value=home)

    def test_make_sandbox_creates_layout(self):
        for p in (self.sb.home, self.sb.relay_home, self.sb.project, self.sb.events / "control"):
            self.assertTrue(p.is_dir())
        self.assertEqual((self.sb.home / "settings.json").read_text(), "{}")

    def test_sandbox_refuses_real_claude_home(self):
        home, patch = self.fake_home()
        bad = [home / ".claude" / "x", home / ".claude", home / "Library/Application Support/Claude Relay" / "x",
               # the home volume can be case-insensitive
               home / ".CLAUDE" / "x", home / "Library/Application Support/claude relay" / "x",
               # the home folder itself and anything that contains a Claude folder
               home, home / "Library", home / "Library/Application Support", self.tmp, Path("/")]
        with patch:
            for path in bad:
                with self.subTest(path=path), self.assertRaises(sandbox.SandboxError):
                    sandbox.make_sandbox(path)
            sandbox.make_sandbox(home / "elsewhere")  # a plain folder in the home is fine
        self.assertEqual(list((home / ".claude").iterdir()), [])
        self.assertEqual(list((home / "Library/Application Support/Claude Relay").iterdir()), [])

    def test_sandbox_refuses_symlinked_folders(self):
        home, patch = self.fake_home()
        for name in ("home", "events", "project", "home/projects", "overlay.json"):
            root = self.tmp / f"linked-{name.replace('/', '-')}"
            link = root / name
            link.parent.mkdir(parents=True)
            link.symlink_to(home / ".claude", target_is_directory=True)
            with self.subTest(name=name), patch, self.assertRaises(sandbox.SandboxError):
                sandbox.make_sandbox(root)
        self.assertEqual(list((home / ".claude").iterdir()), [])

    def test_make_plan_refuses_a_symlinked_plan_folder(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.sb.relay_home / "profiles").mkdir(parents=True)
        (self.sb.relay_home / "profiles" / "a").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(sandbox.SandboxError):
            sandbox.make_plan(self.sb, "a")
        self.assertEqual(list(elsewhere.iterdir()), [])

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
        self.assertIn("PostToolUseFailure", data["hooks"])
        for event, entries in data["hooks"].items():
            command = entries[0]["hooks"][0]["command"]
            self.assertIn(str(self.sb.events), command)
            self.assertIn("recorder.py", command)
        self.assertIs(data["autoContinueAtUsageLimit"], False)
        text = sandbox.write_overlay(self.sb).read_text()
        self.assertNotIn("/.claude/", text)
        self.assertNotIn("bypassPermissions", text)
        self.assertNotIn("dangerously", text)

    def test_overlay_allows_only_c3s_two_echo_commands(self):
        # A wildcard echo rule would let any session run echo with redirects and the like unasked.
        data = json.loads(sandbox.write_overlay(self.sb).read_text())
        self.assertEqual(data["permissions"]["allow"], ["Bash(echo relay-c3-one)", "Bash(echo relay-c3-two)"])

    def test_c3_prompt_names_the_allowed_commands(self):
        from Contracts import c3_live_progress
        for command in sandbox.ECHO_COMMANDS:
            with self.subTest(command=command):
                self.assertIn(command, c3_live_progress.PROMPT)


if __name__ == "__main__":
    unittest.main()
