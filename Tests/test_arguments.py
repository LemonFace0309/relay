from pathlib import Path
import sys
import unittest
import uuid
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from arguments import LaunchArguments
from storage import RelayError


class ArgumentTests(unittest.TestCase):
    def test_resume_keeps_options_but_never_replays_original_prompt(self):
        launch = LaunchArguments(["--model", "sonnet", "--add-dir", "/a path", "ship the transfer"])
        resumed = launch.resumed(launch.session_id, "plan")
        self.assertIn("/a path", resumed)
        self.assertNotIn("ship the transfer", resumed)
        self.assertIn("plan", resumed)

    def test_worktree_is_only_created_once(self):
        launch = LaunchArguments(["--worktree", "branch-one", "hello"])
        self.assertNotIn("--worktree", launch.resumed(launch.session_id))

    def test_explicit_bypass_is_not_added_implicitly(self):
        plain = LaunchArguments([])
        self.assertNotIn("bypassPermissions", plain.resumed(plain.session_id, "bypassPermissions"))
        explicit = LaunchArguments(["--dangerously-skip-permissions"])
        self.assertIn("--dangerously-skip-permissions", explicit.resumed(explicit.session_id))

    def test_current_plan_mode_overrides_initial_edit_or_bypass_permission(self):
        for initial in [["--permission-mode", "acceptEdits"], ["--permission-mode=acceptEdits"],
                        ["--dangerously-skip-permissions"]]:
            launch = LaunchArguments(initial)
            resumed = launch.resumed(launch.session_id, "plan")
            self.assertNotIn("acceptEdits", resumed)
            self.assertNotIn("--permission-mode=acceptEdits", resumed)
            self.assertNotIn("--dangerously-skip-permissions", resumed)
            self.assertIn("plan", resumed)

    def test_cli_settings_are_merged_without_losing_user_hooks(self):
        launch = LaunchArguments(["--settings", '{"hooks":{"Stop":[{"hooks":[]}]},"model":"sonnet"}',
                                  "--settings", '{"hooks":{"Stop":[{"matcher":"x","hooks":[]}]}}'])
        self.assertEqual(len(launch.settings["hooks"]["Stop"]), 2)
        self.assertEqual(launch.settings["model"], "sonnet")
        self.assertNotIn("--settings", launch.initial)

    def test_hook_disabling_and_nonpersistent_modes_fail_clearly(self):
        for flag in ["--safe-mode", "--bare", "--print", "--no-session-persistence"]:
            with self.subTest(flag=flag), self.assertRaises(RelayError):
                LaunchArguments([flag])

    def test_unknown_or_ambiguous_options_do_not_silently_break_handoff(self):
        for args in [["--invented"], ["--resume"], ["--resume", "a name"],
                     ["--resume", str(uuid.uuid4()), "--continue"]]:
            with self.subTest(args=args), self.assertRaises(RelayError):
                LaunchArguments(args)


if __name__ == "__main__":
    unittest.main()
