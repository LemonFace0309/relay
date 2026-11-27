import json
from pathlib import Path
import shlex
import subprocess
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
        self.assertLessEqual(overlay.QUICK_TIMEOUT, 5)  # a hung interpreter holds a prompt this long at most
        # Nothing holds, so the hook is told to wait for nothing. It's Relay's own copy of hook.py, and whatever happens
        # to that, the shell Claude Code runs it in says it went fine.
        commands = {g["hooks"][0]["command"] for gs in data["hooks"].values() for g in gs}
        self.assertEqual(commands, {shlex.join([self.cfg.python, "-I", str(self.cfg.host / "hook.py"), "hook",
                                                "--root", str(self.cfg.host)]) + "; exit 0"})
        self.assertEqual(data["statusLine"], {"type": "command", "command": overlay.hook_command(self.cfg, "statusline")})
        self.assertTrue(data["statusLine"]["command"].endswith("; exit 0"))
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

    def test_a_hook_whose_script_has_gone_lets_claude_carry_on(self):   # final review C1
        # Python exits 2 for a script it can't open, and Claude Code takes 2 from a hook as a block: UserPromptSubmit
        # would refuse Charles's prompt, and Stop would push Claude on. A checkout of another branch in the served
        # ~/Developer/relay, a rename or a deploy rewriting the file: none of it may reach a chat.
        self.cfg.hook_script = self.cfg.host / "gone" / "hook.py"
        data = overlay.rc_settings(self.cfg)
        commands = [(event, g["hooks"][0]["command"]) for event, gs in data["hooks"].items() for g in gs]
        for event, command in commands + [("statusLine", data["statusLine"]["command"])]:
            with self.subTest(event=event):
                ran = subprocess.run(command, shell=True, input=json.dumps({"hook_event_name": event}), text=True,
                                     capture_output=True, timeout=10)
                self.assertEqual((ran.returncode, ran.stdout), (0, ""))
                self.assertIn("can't open file", ran.stderr)  # as Claude Code shows a hook's error, nothing more

    def test_every_hook_runs_relays_own_copy_of_hook_py(self):   # final review C1
        # A copy in Relay's own folder, beside rc-settings.json, as the pinned Claude Code is: the repository's file
        # can go at any time.
        self.assertEqual(self.cfg.hook_script, self.cfg.host / "hook.py")
        self.assertEqual(self.cfg.hook_source, ROOT / "Host" / "hook.py")
        source = self.cfg.test_tmp / "repo" / "hook.py"
        source.parent.mkdir()
        source.write_text("# hook.py as one deploy has it\n")
        self.cfg.hook_source = source
        self.assertFalse(self.cfg.hook_script.exists())
        self.assertTrue(overlay.write_hook(self.cfg))
        copy = self.cfg.hook_script
        self.assertEqual(copy.read_bytes(), source.read_bytes())
        kept = copy.stat()
        self.assertFalse(overlay.write_hook(self.cfg))  # the same, so it's left as it is
        self.assertEqual((copy.stat().st_ino, copy.stat().st_mtime_ns), (kept.st_ino, kept.st_mtime_ns))
        source.write_text("# hook.py as the next deploy has it\n")
        self.assertTrue(overlay.write_hook(self.cfg))  # changed: replaced whole, never rewritten in place
        self.assertEqual(copy.read_bytes(), source.read_bytes())
        self.assertNotEqual(copy.stat().st_ino, kept.st_ino)
        self.assertEqual(list(copy.parent.glob(".hook.py*")), [])
        source.unlink()  # a checkout of a branch without it: the copy stays as it was
        with self.assertLogs("relay.host", "WARNING"):
            self.assertFalse(overlay.write_hook(self.cfg))
        self.assertEqual(copy.read_text(), "# hook.py as the next deploy has it\n")
        # Writing the settings writes the copy they name, so no chat ever runs settings whose hook isn't there.
        self.cfg.hook_source = ROOT / "Host" / "hook.py"
        copy.unlink()
        overlay.write_rc_settings(self.cfg)
        self.assertEqual(copy.read_bytes(), (ROOT / "Host" / "hook.py").read_bytes())

    def test_remote_control_paths(self):
        self.assertEqual(self.cfg.check_root, self.cfg.host / "check")
        self.assertEqual(self.cfg.releases, self.cfg.host / "claude")


if __name__ == "__main__":
    unittest.main()
