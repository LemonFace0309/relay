import hashlib
import io
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, cli, launchagent  # noqa: E402
from Host.db import HostDB  # noqa: E402


class CLITests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)

    def run_cli(self, *argv, stdin=""):
        out = io.StringIO()
        code = cli.main(list(argv), cfg=self.cfg, out=out, stdin=io.StringIO(stdin))
        return code, out.getvalue()

    def test_ls_lists_sessions_with_their_states(self):
        self.assertEqual(self.run_cli("ls"), (0, "No sessions yet. Start one with: python3 -m Host new <folder>\n"))
        self.db.upsert("sessions", {"id": "7f3c9a1e-0000-4000-8000-000000000001", "plan": "a", "state": "running",
                                    "cwd": "/Users/charles/Developer/gleam", "title": "Fix the lesson list",
                                    "created": 1.0, "updated": 2.0})
        self.db.upsert("sessions", {"id": "7f3c9a1e-0000-4000-8000-000000000002", "plan": "b", "state": "parked",
                                    "cwd": "/Users/charles/Developer/relay", "created": 3.0, "updated": 3.0})
        self.db.upsert("sessions", {"id": "archived-one", "plan": "a", "state": "stopped", "cwd": "/x/old",
                                    "created": 4.0, "updated": 4.0, "archived": 1})
        code, out = self.run_cli("ls")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), ["ID", "STATE", "PLAN", "PROJECT", "TITLE"])
        self.assertEqual(lines[1].split(), ["7f3c9a1e-0000-4000-8000-000000000001", "running", "a", "gleam", "Fix",
                                            "the", "lesson", "list"])
        self.assertEqual(lines[2].split(), ["7f3c9a1e-0000-4000-8000-000000000002", "parked", "b", "relay", "-"])
        self.assertEqual(len(lines), 3)

    def test_pair_prints_a_token_and_stores_its_hash(self):
        code, out = self.run_cli("pair", "macbook")
        self.assertEqual(code, 0)
        (token,) = re.findall(r"^    (\S+)$", out, re.M)
        self.assertGreaterEqual(len(token), 40)
        (device,) = self.db.rows("devices")
        self.assertEqual(device["name"], "macbook")
        self.assertEqual(device["token_hash"], hashlib.sha256(token.encode()).hexdigest())
        self.db.close()
        stored = b"".join(p.read_bytes() for p in self.cfg.host.glob("host.db*"))
        self.assertNotIn(token.encode(), stored)  # only its hash is kept
        other = re.findall(r"^    (\S+)$", self.run_cli("pair", "phone")[1], re.M)[0]
        self.assertNotEqual(other, token)

    def test_install_writes_an_aqua_only_agent(self):
        calls = []

        def fake_launchctl(*args):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with mock.patch.object(launchagent, "launchctl", side_effect=fake_launchctl):
            code, out = self.run_cli("install")
        self.assertEqual(code, 0)
        path = self.cfg.launch_agents / "dev.relay.host.plist"
        self.assertIn(str(path), out)
        with open(path, "rb") as f:
            agent = plistlib.load(f)
        self.assertEqual(agent["Label"], "dev.relay.host")
        self.assertEqual(agent["LimitLoadToSessionType"], "Aqua")  # the logged-in GUI session, never SSH
        self.assertIs(agent["KeepAlive"], True)
        self.assertEqual(agent["ProcessType"], "Interactive")
        self.assertIs(agent["AbandonProcessGroup"], True)  # stopping the host never takes tmux and its sessions
        self.assertEqual(agent["ProgramArguments"], ["/usr/bin/python3", "-B", "-m", "Host", "serve"])
        self.assertEqual(agent["WorkingDirectory"], str(ROOT))
        env = agent["EnvironmentVariables"]
        self.assertEqual((env["RELAY_HOST_ROOT"], env["RELAY_CLAUDE_BIN"]), (str(self.cfg.root), self.cfg.claude_bin))
        self.assertIn("/opt/homebrew/bin", env["PATH"].split(":"))
        self.assertEqual(agent["StandardErrorPath"], str(self.cfg.logs / "host.log"))
        domain = f"gui/{os.getuid()}"
        self.assertEqual(calls, [("bootout", f"{domain}/dev.relay.host"), ("bootstrap", domain, str(path))])

    def test_doctor_reports_signed_out_plans(self):
        for plan_id in ("a", "b"):
            self.assertEqual(self.run_cli("plans", "add", plan_id, f"Plan {plan_id.upper()}")[0], 0)
        host_fakes.sign_in(self.cfg, "a")
        code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        checks = {name: status for status, name in re.findall(r"^(ok|FAIL)\s+(.+)$", out, re.M)}
        self.assertEqual(checks["Plan a signed in · ch•••@example.com, max"], "ok")
        self.assertEqual(checks["Plan b signed in · Run Add plan again"], "FAIL")
        self.assertIn("Plan a shared-home links · all linked", out)
        self.assertRegex(out, r"(?m)^ok\s+Claude Code · 2\.1\.330")

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_plans_new_transfer_and_attach_from_the_command_line(self):
        for plan_id in ("a", "b"):
            self.run_cli("plans", "add", plan_id, f"Plan {plan_id.upper()}")
        code, out = self.run_cli("plans", "login", "a", stdin="good-code\n")
        self.assertEqual(code, 0)
        self.assertIn("https://claude.ai/oauth/authorize?code=true&client_id=fake&state=a", out)
        self.assertIn("Plan a is signed in", out)
        host_fakes.sign_in(self.cfg, "b")
        code, out = self.run_cli("plans")
        self.assertRegex(out, r"(?m)^\* a\s+Plan A\s+ok\b")
        self.assertRegex(out, r"(?m)^  b\s+Plan B\s+ok\b")
        project = self.cfg.test_tmp / "projects" / "gleam"
        project.mkdir(parents=True)
        code, out = self.run_cli("new", str(project))
        self.assertEqual(code, 0)
        sid = out.split()[-1]
        host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"))
        code, out = self.run_cli("transfer", "b")
        self.assertEqual(code, 0)
        self.assertIn("Moved to Plan B", out)
        self.assertEqual(self.db.setting("current_plan"), "b")
        with mock.patch.object(os, "execvp") as execvp:
            self.run_cli("attach", sid[:8])
        execvp.assert_called_once_with(self.cfg.tmux_bin, [self.cfg.tmux_bin, "-L", self.cfg.socket,
                                                           "attach-session", "-t", f"relay:{sid}"])
        self.assertEqual(self.run_cli("attach", "nope")[0], 1)

    def updating(self):
        """The host as `python3 -m Host claude …` builds it, with plan a and Claude Code 2.1.332 pinned, Claude's
        release server offering 2.1.340, and the release test a fake."""
        from Host import daemon
        app = daemon.HostApp(self.cfg)
        app.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        app.plans.refresh()
        app.updater.fetch = host_fakes.ReleaseServer(self.cfg, "2.1.340")
        app.updater.check = host_fakes.FakeCheck()
        self.cfg.claude_bin = str(host_fakes.install_claude(self.cfg, "2.1.332"))
        app.updater.adopt()
        patcher = mock.patch.object(cli, "_app", return_value=app)
        patcher.start()
        self.addCleanup(patcher.stop)
        return app

    def test_claude_check_tries_the_latest_release_now_and_says_how_it_went(self):
        from Host.release_check import CheckResult
        app = self.updating()
        code, out = self.run_cli("claude", "check")
        self.assertEqual(code, 0)
        self.assertEqual(out, "Checking Claude Code's latest release. This can take a few minutes.\n"
                              "Claude Code 2.1.340 passed Relay's checks. The server, chat, move and usage steps "
                              "passed. Relay uses it now, and the folders start again on it once no reply is under "
                              "way.\n")
        self.assertEqual(self.db.setting("claude_version"), "2.1.340")
        code, out = self.run_cli("claude", "check")
        self.assertEqual((code, out.splitlines()[-1]), (0, "Claude Code 2.1.340 passed Relay's checks. The server, "
                                                           "chat, move and usage steps passed. Relay uses it already."))
        app.updater.fetch.latest = "2.1.341"
        app.updater.check.results = [CheckResult(False, "chat", "The chat didn't reply within 60 seconds.")]
        code, out = self.run_cli("claude", "check")
        self.assertEqual((code, out.splitlines()[-1]), (1, "Claude Code 2.1.341 didn't pass Relay's checks at the "
                                                           "chat step: The chat didn't reply within 60 seconds. Relay "
                                                           "stays on 2.1.340."))
        app.updater.fetch.fails = {"/latest": HostError("Couldn't reach Claude's release server.")}
        code, out = self.run_cli("claude", "check")
        self.assertEqual((code, out.splitlines()[-1]), (1, "Relay couldn't look for a new Claude Code: Couldn't "
                                                           "reach Claude's release server."))
        app.updater.fetch.fails, app.updater.fetch.latest = {}, "2.1.300"
        code, out = self.run_cli("claude", "check")
        self.assertEqual((code, out.splitlines()[-1]), (0, "Relay uses Claude Code 2.1.340, and no newer release "
                                                           "is out."))

    def test_claude_check_waits_like_a_look_for_a_plan_its_move_can_go_to(self):
        app = self.updating()
        app.plans.add("b", "Plan B")  # signed out: the test's chat has no plan to move to
        code, out = self.run_cli("claude", "check")
        self.assertEqual((code, out.splitlines()[-1]), (1, "Relay tests each new Claude Code with a move to another "
                                                           "plan. Sign in to Plan B again, and the next look tests "
                                                           "2.1.340."))
        self.assertEqual((self.db.setting("claude_version"), app.updater.check.runs), ("2.1.332", []))

    def test_claude_use_goes_back_to_a_kept_version(self):
        app = self.updating()
        app.updater.check_now()  # 2.1.340 passes and is pinned
        self.assertEqual(self.run_cli("claude", "use", "2.1.332"), (0, (
            "Relay uses Claude Code 2.1.332 now. The folders start again on it once no reply is under way.\n")))
        self.assertEqual((self.db.setting("claude_version"), self.cfg.claude()),
                         ("2.1.332", str(self.cfg.releases / "2.1.332" / "claude")))
        self.assertEqual(self.run_cli("claude", "use", "2.1.332"), (0, "Relay uses Claude Code 2.1.332 already.\n"))
        self.assertEqual(self.run_cli("claude", "use", "2.1.200"),
                         (1, "Relay doesn't keep Claude Code 2.1.200. It keeps 2.1.332 and 2.1.340.\n"))
        code, out = self.run_cli("claude")
        self.assertEqual(code, 2)
        self.assertIn("usage: python3 -m Host claude check", out)

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_the_daemon_catches_up_after_a_restart(self):
        from Host import HostError, daemon
        from Contracts.tmux_session import Tmux
        app = daemon.HostApp(self.cfg)
        app.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        app.startup()
        project = self.cfg.test_tmp / "projects" / "gleam"
        project.mkdir(parents=True)
        host_fakes.set_mode(self.cfg, hold_turn=True)
        idle, busy = app.sessions.create(project), app.sessions.create(project)
        host_fakes.wait_until(lambda: app.tick() or (app.db.get("sessions", idle)["state"] == "idle"
                                                     and app.db.get("sessions", busy)["state"] == "idle"))
        app.sessions.queue_prompt(busy, "p1", "long job")
        host_fakes.wait_until(lambda: app.tick() or app.db.get("sessions", busy)["state"] == "running")
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()  # the mini restarts
        restarted = daemon.HostApp(self.cfg)
        restarted.startup()
        self.assertEqual(restarted.db.get("sessions", idle)["state"], "parked")
        self.assertEqual(restarted.db.get("sessions", busy)["state"], "stopped")
        self.assertEqual(restarted.db.setting("claude_version"), "2.1.330")
        self.assertTrue(self.cfg.overlay.exists())
        self.assertIsNotNone(restarted.tmux.window("relay"))  # the server is back
        # The parked one starts again on its next prompt; the stopped one waits for Resume.
        restarted.sessions.settle = 0.2
        restarted.sessions.queue_prompt(idle, "p2", "after the restart")
        host_fakes.wait_until(lambda: restarted.tick() or restarted.db.get("prompts", "p2")["status"] == "delivered")
        self.assertEqual(restarted.db.get("sessions", busy)["state"], "stopped")
        # A second daemon on the same root refuses to start.
        lock = daemon._single(self.cfg)
        try:
            with self.assertRaises(HostError):
                daemon._single(self.cfg)
        finally:
            os.close(lock)


if __name__ == "__main__":
    unittest.main()
