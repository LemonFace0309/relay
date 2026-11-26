import json
from pathlib import Path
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
        self.assertEqual(data["statusLine"], overlay.overlay(self.cfg)["statusLine"])
        self.assertIs(data["skipDangerousModePermissionPrompt"], True)
        self.assertIs(data["autoContinueAtUsageLimit"], False)
        path = overlay.write_rc_settings(self.cfg)
        self.assertEqual((path, json.loads(path.read_text())), (self.cfg.rc_settings, data))
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_remote_control_paths(self):
        self.assertEqual(self.cfg.check_root, self.cfg.host / "check")
        self.assertEqual(self.cfg.releases, self.cfg.host / "claude")


if __name__ == "__main__":
    unittest.main()
