import json
from pathlib import Path
import shlex
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import overlay  # noqa: E402


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)

    def test_remote_control_settings_never_hold_a_prompt(self):
        data = overlay.rc_settings(self.cfg)
        self.assertEqual(set(data["hooks"]), {"SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd"})
        self.assertTrue(all(g["hooks"][0]["timeout"] == overlay.QUICK_TIMEOUT for gs in data["hooks"].values() for g in gs))
        # Nothing holds, so the hook is told to wait for nothing.
        commands = {g["hooks"][0]["command"] for gs in data["hooks"].values() for g in gs}
        self.assertEqual([shlex.split(c) for c in commands], [[self.cfg.python, "-I", str(self.cfg.hook_script), "hook",
                                                              "--root", str(self.cfg.host)]])
        self.assertEqual(data["statusLine"], {"type": "command", "command": overlay.hook_command(self.cfg, "statusline")})
        self.assertIs(data["skipDangerousModePermissionPrompt"], True)
        # Claude Code's default for the usage limit: a chat a limit stopped carries on after the reset.
        self.assertNotIn("autoContinueAtUsageLimit", data)
        overlay.write_rc_settings(self.cfg)
        self.assertEqual(json.loads(self.cfg.rc_settings.read_text()), data)
        self.assertEqual(self.cfg.rc_settings.stat().st_mode & 0o777, 0o644)

    def test_remote_control_settings_are_written_only_when_what_they_hold_changes(self):
        # A server keeps the file's hash from its start: a file written again, even the same, must not change it.
        path = self.cfg.rc_settings
        self.assertFalse(overlay.rc_settings_current(self.cfg))
        self.assertTrue(overlay.write_rc_settings(self.cfg))
        written, kept = path.read_bytes(), path.stat()
        self.assertTrue(overlay.rc_settings_current(self.cfg))
        self.assertFalse(overlay.write_rc_settings(self.cfg))
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (kept.st_ino, kept.st_mtime_ns))
        path.write_bytes(written + b"\n")  # a chat in bypass mode edits it
        self.assertFalse(overlay.rc_settings_current(self.cfg))
        self.assertTrue(overlay.write_rc_settings(self.cfg))
        self.assertEqual(path.read_bytes(), written)
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_remote_control_paths(self):
        self.assertEqual(self.cfg.check_root, self.cfg.host / "check")
        self.assertEqual(self.cfg.releases, self.cfg.host / "claude")


if __name__ == "__main__":
    unittest.main()
