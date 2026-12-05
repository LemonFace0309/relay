import hashlib
import io
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.tmux_session import Tmux  # noqa: E402
from Host import HostError, cli, launchagent, overlay  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.tmux import NOT_RUNNING  # noqa: E402


def over_ssh():
    """A plain SSH session, as its environment says, for the commands run from here on. host_fakes.make_host leaves
    the environment as Terminal on the mini has it."""
    return mock.patch.dict(os.environ, SSH_CONNECTION="100.101.102.103 52344 100.64.0.7 22", SSH_TTY="/dev/ttys004")


class CLITests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)

    def run_cli(self, *argv, stdin=""):
        out = io.StringIO()
        code = cli.main(list(argv), cfg=self.cfg, out=out, stdin=io.StringIO(stdin))
        return code, out.getvalue()

    def test_ls_lists_sessions_with_their_states(self):
        self.assertEqual(self.run_cli("ls"), (0, "No sessions yet. Start a chat from Claude's apps, in a folder Relay "
                                                 "serves.\n"))
        self.db.upsert("sessions", {"id": "7f3c9a1e-0000-4000-8000-000000000001", "plan": "a", "state": "running",
                                    "cwd": "/Users/someone/Developer/gleam", "title": "Fix the lesson list",
                                    "created": 1.0, "updated": 2.0})
        self.db.upsert("sessions", {"id": "7f3c9a1e-0000-4000-8000-000000000002", "plan": "b", "state": "parked",
                                    "cwd": "/Users/someone/Developer/relay", "created": 3.0, "updated": 3.0})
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

    def test_a_command_that_starts_programs_has_relays_tmux_server_up_first(self):
        app = mock.Mock()
        with mock.patch.object(cli, "_app", return_value=app) as made:
            self.assertIs(cli._starting(self.cfg), app)
        made.assert_called_once_with(self.cfg)
        app.tmux.ensure_server.assert_called_once_with()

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
        # Relay Host hasn't checked them yet, so doctor reads them itself, in Terminal on the mini.
        signed_in = "Plan a signed in · ch•••@example.com, max · not checked by Relay Host yet"
        self.assertEqual(checks[signed_in], "ok")
        self.assertEqual(checks["Plan b signed in · Signed out · not checked by Relay Host yet. To sign it in again, "
                                "choose Sign in again… on the plan in Relay for Mac, or run on the mini: python3 -m "
                                "Host plans login b"], "FAIL")
        self.assertIn("Plan a shared-home links · all linked", out)
        self.assertRegex(out, r"(?m)^ok\s+Claude Code · 2\.1\.330")

    def test_doctor_reads_a_sign_in_relay_host_last_saw_signed_out_and_records_nothing(self):
        # Charles signs plan b in from Terminal on the mini, after Relay Host last checked it.
        from Host import daemon
        host = daemon.HostApp(self.cfg)
        host.plans.add("b", "Plan B")
        host.plans.refresh()
        recorded = self.db.get("plans", "b")["auth"]
        host_fakes.sign_in(self.cfg, "b")
        code, out = self.run_cli("doctor")
        self.assertIn("ok   Plan b signed in · ch•••@example.com, max · read just now: Relay Host records it at its "
                      "next check", out)
        self.assertEqual(self.db.get("plans", "b")["auth"], recorded)
        host_fakes.sign_in(self.cfg, "b", loggedIn=False)  # and one that's really signed out says so
        self.assertIn("FAIL Plan b signed in · Signed out · read just now. To sign it in again, choose Sign in again… "
                      "on the plan in Relay for Mac, or run on the mini: python3 -m Host plans login b",
                      self.run_cli("doctor")[1])

    def test_doctor_checks_that_relays_copy_of_the_hook_runs(self):   # final review C1
        def hook():
            out = self.run_cli("doctor")[1]
            return next((status, detail) for status, name, detail in re.findall(r"^(ok|FAIL)\s+(.+?) · (.*)$", out, re.M)
                        if name == "Relay's hook")
        again = "Relay Host writes it afresh when it starts: python3 -m Host install"
        self.assertEqual(hook(), ("FAIL", f"{self.cfg.hook_script} isn't there. {again}"))
        overlay.write_hook(self.cfg)
        self.assertEqual(hook(), ("ok", str(self.cfg.hook_script)))
        (self.cfg.host / "hook.py").write_text("import sys\nsys.exit('hook.py: something broke')\n")  # it fails
        self.assertEqual(hook(), ("FAIL", f"{self.cfg.hook_script} didn't run: hook.py: something broke. {again}"))
        self.assertEqual(list(self.cfg.spool.iterdir()), [])  # doctor's own run spooled nothing ingest reads

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_a_sign_in_that_didnt_take_shows_claude_codes_screen_without_the_pasted_code(self):
        self.run_cli("plans", "add", "c", "Plan C")
        code, out = self.run_cli("plans", "login", "c", stdin="bad-code\n")
        self.assertEqual(code, 1)
        self.assertIn("Plan c isn't signed in yet.\n", out)
        self.assertIn("Invalid code.", out)
        self.assertNotIn("bad-code", out)

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_plans_resume_transfer_and_attach_from_the_command_line(self):
        for plan_id in ("a", "b"):
            self.run_cli("plans", "add", plan_id, f"Plan {plan_id.upper()}")
        code, out = self.run_cli("plans", "login", "a", stdin="good-code\n")
        self.assertEqual(code, 0)
        self.assertIn("https://claude.ai/oauth/authorize?code=true&client_id=fake&state=a", out)
        self.assertIn("Plan a is signed in", out)
        host_fakes.sign_in(self.cfg, "b")
        from Host import daemon
        daemon.HostApp(self.cfg).plans.refresh()  # Relay Host checks them: a command records no sign-in
        code, out = self.run_cli("plans")
        self.assertRegex(out, r"(?m)^\* a\s+Plan A\s+ok\b")
        self.assertRegex(out, r"(?m)^  b\s+Plan B\s+ok\b")
        project = self.cfg.test_tmp / "projects" / "gleam"
        project.mkdir(parents=True)
        # Chats start in Claude's apps now, so the command line starts none (C1, hunt 2B).
        code, out = self.run_cli("new", str(project))
        self.assertEqual(code, 2)
        self.assertTrue(out.startswith("Unknown command: new\n"))
        self.assertNotIn(" new ", cli.USAGE)
        # One at rest comes back by hand, in Remote Control.
        sid = "7f3c9a1e-0000-4000-8000-000000000001"
        self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": str(project), "state": "parked", "created": 1.0,
                                    "updated": 1.0, "remote": "window",
                                    "transcript": str(host_fakes.transcript_of(self.cfg, sid))})
        code, out = self.run_cli("resume", sid[:8])
        self.assertEqual((code, out), (0, f"Started {sid} again on plan a.\n"))
        (launch,) = host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"))
        self.assertEqual(launch["argv"][:3], ["--resume", sid, "--remote-control"])
        code, out = self.run_cli("transfer", "b")
        self.assertEqual(code, 0)
        self.assertIn("Moved to Plan B", out)
        self.assertEqual(self.db.setting("current_plan"), "b")
        with mock.patch.object(os, "execvp") as execvp:
            self.run_cli("attach", sid[:8])
        execvp.assert_called_once_with(self.cfg.tmux_bin, [self.cfg.tmux_bin, "-L", self.cfg.socket,
                                                           "attach-session", "-t", f"relay:{sid}"])
        self.assertEqual(self.run_cli("attach", "nope")[0], 1)

    def test_transfer_prints_every_notice_the_move_posted(self):   # E11
        for plan_id in ("a", "b"):
            self.run_cli("plans", "add", plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id)
        from Host import daemon
        daemon.HostApp(self.cfg).plans.refresh()
        project = self.cfg.test_tmp / "projects" / "gleam"
        project.mkdir(parents=True)
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / "asked.jsonl"
        transcript.parent.mkdir(parents=True)
        host_fakes.begin_turn(transcript, "Fix the login screen", replied=False)  # Claude hadn't begun to answer
        now = time.time()
        self.db.upsert("sessions", {"id": "asked", "plan": "a", "cwd": str(project), "state": "running",
                                    "created": now, "updated": now, "last_activity": now, "remote": "server",
                                    "title": "Fix the login screen", "transcript": str(transcript)})
        code, out = self.run_cli("transfer", "b")
        self.assertEqual((code, out), (0, "Relay moved gleam: Fix the login screen before Claude answered its last "
                                          "prompt, so it didn't send it on. Send it again if you still want it.\n"
                                          "Moved to Plan B\n1 session(s) moved, 0 couldn't move.\n"))

    def test_a_move_from_the_command_line_writes_to_relay_hosts_log(self):   # G4
        for plan_id in ("a", "b"):
            self.run_cli("plans", "add", plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id)
        from Host import daemon
        daemon.HostApp(self.cfg).plans.refresh()
        project = self.cfg.test_tmp / "projects" / "gleam"
        project.mkdir(parents=True)
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / "asked.jsonl"
        transcript.parent.mkdir(parents=True)
        host_fakes.begin_turn(transcript, "Fix the login screen", replied=False)
        now = time.time()
        self.db.upsert("sessions", {"id": "asked", "plan": "a", "cwd": str(project), "state": "running",
                                    "created": now, "updated": now, "last_activity": now, "remote": "server",
                                    "title": "Fix the login screen", "transcript": str(transcript)})
        self.assertEqual(self.run_cli("transfer", "b")[0], 0)
        lines = (self.cfg.logs / "host.log").read_text().splitlines()
        self.assertTrue(lines)
        self.assertTrue(all("[python3 -m Host transfer]" in line for line in lines), lines)
        said = "\n".join(lines)
        self.assertRegex(said, r"transfer tr_\w+: to b, 1 sessions")
        self.assertIn("asked's cut-off turn doesn't carry on after the move: Claude hadn't begun to answer, so "
                      "Charles is told", said)
        self.assertNotIn("Fix the login screen", said)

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

    def test_claude_check_on_a_plan_signed_out_says_so(self):   # final review, Minor 5
        app = self.updating()
        lapsed = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 3600))
        for auth, said in (({"loggedIn": False}, "Plan A is signed out"),
                           ({"loginExpiresAt": lapsed}, "Plan A's sign-in expired")):
            with self.subTest(said=said):
                host_fakes.sign_in(self.cfg, "a", **auth)
                app.plans.refresh()
                code, out = self.run_cli("claude", "check")
                self.assertEqual((code, out.splitlines()[-1]), (1, (
                    f"{said}, so Relay can't check Claude Code's releases on it. Sign it in again: "
                    "python3 -m Host plans login a")))
        self.assertEqual(app.updater.check.runs, [])

    def test_attach_on_a_chat_its_server_runs_says_where_it_runs(self):   # final review, Minor 5
        # Such a chat has no window of Relay's, and a resume by hand is refused while it runs.
        sid = "7f3c9a1e-0000-4000-8000-00000000000a"
        worktree = self.cfg.projects_root / "gleam" / ".claude" / "worktrees" / "fix-login"  # a chat in its own
        self.db.upsert("sessions", {"id": sid, "plan": "a", "state": "running", "remote": "server", "created": 1.0,
                                    "updated": 1.0, "cwd": str(worktree)})
        self.assertEqual(self.run_cli("attach", sid[:8]), (1, (
            "This chat runs in the Remote Control server for gleam, with no terminal of its own. Open it in Claude's "
            "apps.\n")))
        self.db.upsert("sessions", {"id": sid, "state": "parked"})  # ended with its server: a resume brings it back
        self.assertEqual(self.run_cli("attach", sid[:8]), (1, (
            "This session is parked with no terminal. Start it with: python3 -m Host resume 7f3c9a1e\n")))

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
        idle, busy = host_fakes.chat_window(app.sessions, project), host_fakes.chat_window(app.sessions, project)
        host_fakes.wait_until(lambda: app.tick() or (app.db.get("sessions", idle)["state"] == "idle"
                                                     and app.db.get("sessions", busy)["state"] == "idle"))
        app.tmux.paste(busy, "long job")  # from Charles's phone
        app.tmux.enter(busy)
        host_fakes.wait_until(lambda: app.tick() or app.db.get("sessions", busy)["state"] == "running")
        for sid in (idle, busy):  # quiet for more than three days, so neither comes back on its own
            app.db.upsert("sessions", {"id": sid, "last_activity": time.time() - 4 * 86400})
        # The mini restarts: tmux goes, and its programs end, each running its SessionEnd first.
        host_fakes.end_tmux(Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin))
        (self.cfg.host / "hook.py").write_text("# hook.py as an earlier deploy had it\n")
        restarted = daemon.HostApp(self.cfg)
        restarted.startup()
        self.assertEqual(restarted.db.get("sessions", idle)["state"], "parked")
        self.assertEqual(restarted.db.get("sessions", busy)["state"], "stopped")
        self.assertEqual(restarted.db.setting("claude_version"), "2.1.330")
        self.assertTrue(self.cfg.rc_settings.exists())
        # Relay's copy of hook.py is this Relay's again, though rc-settings.json, unchanged, wasn't written.
        self.assertEqual(self.cfg.hook_script.read_bytes(), self.cfg.hook_source.read_bytes())
        self.assertIsNotNone(restarted.tmux.window("relay"))  # the server is back
        # A second daemon on the same root refuses to start.
        lock = daemon._single(self.cfg)
        try:
            with self.assertRaises(HostError):
                daemon._single(self.cfg)
        finally:
            os.close(lock)


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class OverSSHTests(unittest.TestCase):
    """Commands over plain SSH, where macOS keeps the login keychain from Claude Code, so it says every plan is
    signed out (the fake's over_ssh mode). Only Relay Host's own process, in Charles's login session, records a
    sign-in (Ruling 30): a command shows Relay Host's record, and never reads one over SSH."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        from Host import daemon
        host = daemon.HostApp(self.cfg)  # Relay Host, which records each plan's sign-in
        for plan_id in ("a", "b"):
            host.plans.add(plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}{plan_id}@example.com")
        host.plans.refresh()
        host.tmux.ensure_server()  # Relay Host started its tmux server at login, in Charles's session
        self.recorded = self.record()
        host_fakes.set_mode(self.cfg, over_ssh=True)
        ssh = over_ssh()
        ssh.start()
        self.addCleanup(ssh.stop)
        self.read = len(host_fakes.calls(self.cfg, "auth-status"))

    def record(self):
        return {row["id"]: row["auth"] for row in self.db.rows("plans")}

    def run_cli(self, *argv, stdin=""):
        out = io.StringIO()
        code = cli.main(list(argv), cfg=self.cfg, out=out, stdin=io.StringIO(stdin))
        return code, out.getvalue()

    def assertNothingRead(self):
        """No sign-in was read over SSH, Relay Host's record stands, and a plan it hasn't checked has none."""
        self.assertEqual(len(host_fakes.calls(self.cfg, "auth-status")), self.read)
        self.assertEqual(self.record(), dict(dict.fromkeys(self.record()), **self.recorded))

    def test_plans_over_ssh_shows_relay_hosts_record_and_records_nothing(self):
        code, out = self.run_cli("plans")
        self.assertEqual(code, 0)
        for line in (r"\* a\s+Plan A\s+ok\s+aa•••@example\.com", r"  b\s+Plan B\s+ok\s+bb•••@example\.com"):
            self.assertRegex(out, rf"(?m)^{line}\s.*· checked by Relay Host just now$")
        self.assertNothingRead()

    def test_doctor_over_ssh_shows_relay_hosts_record_and_records_nothing(self):
        code, out = self.run_cli("doctor")
        self.assertIn("ok   Plan a signed in · aa•••@example.com, max · checked by Relay Host just now", out)
        self.assertIn("ok   Plan b signed in · bb•••@example.com, max · checked by Relay Host just now", out)
        self.assertNotIn("To sign it in again", out)
        self.assertNothingRead()

    def test_doctor_over_ssh_says_what_relay_host_last_saw_of_a_plan_signed_out(self):
        self.db.upsert("plans", {"id": "b", "auth": {"loggedIn": False, "checkedAt": time.time() - 7 * 60}})
        self.recorded = self.record()
        code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("FAIL Plan b signed in · Relay Host saw it signed out 7 minutes ago, and checks again in about "
                      "3 minutes. From an SSH session Relay can't read it itself: run doctor in Terminal on the mini "
                      "to see it now.", out)
        self.assertNotIn("To sign it in again", out)
        self.assertNothingRead()

    def test_doctor_over_ssh_says_it_cant_confirm_a_plan_relay_host_hasnt_checked(self):
        self.run_cli("plans", "add", "c", "Plan C")  # added from the terminal: Relay Host hasn't checked it yet
        host_fakes.sign_in(self.cfg, "c")
        code, out = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("FAIL Plan c signed in · Relay can't confirm it from an SSH session, as macOS keeps the login "
                      "keychain from it there, and Relay Host hasn't checked it yet. Run doctor in Terminal on the "
                      "mini, or look at the panel once Relay Host runs.", out)
        self.assertNotIn("To sign it in again", out)
        self.assertNothingRead()

    def test_a_host_started_over_ssh_records_no_sign_in_either(self):
        # `python3 -m Host serve` typed over SSH, with the LaunchAgent booted out: Relay Host's own process, but in a
        # session that can't read the login keychain.
        from Host import daemon
        daemon.HostApp(self.cfg).plans.refresh()  # as serve builds it, and as its start and every ten minutes refresh
        self.assertNothingRead()

    def test_signing_in_over_ssh_says_it_cant_confirm_and_records_nothing(self):
        # Claude Code's sign-in runs in Relay's tmux, in the login session, so it works over SSH. Only the answer
        # can't be read back from here.
        self.run_cli("plans", "add", "c", "Plan C")
        code, out = self.run_cli("plans", "login", "c", stdin="good-code\n")
        self.assertEqual(code, 1)
        self.assertTrue(out.endswith(
            "Relay can't confirm the sign-in from an SSH session, as macOS keeps the login keychain from it there. "
            "Claude Code said: Login successful.\n"
            "Relay Host checks it within 10 minutes, and the panel and python3 -m Host plans show it then.\n"), out)
        self.assertNotIn("good-code", out)  # the code pasted into Claude Code's window stays there
        self.assertNothingRead()

    def test_signing_in_over_ssh_never_prints_the_pasted_code_while_claude_code_is_still_at_it(self):
        # The wait for Claude Code ends with it still at work: its prompt, with the code after it, is its last line.
        from Host import plans as hostplans
        host_fakes.set_mode(self.cfg, over_ssh=True, login_stays=True)
        self.run_cli("plans", "add", "c", "Plan C")
        paste = hostplans.Plans.signin_code
        with mock.patch.object(hostplans.Plans, "signin_code",
                               lambda plans, plan_id, code: paste(plans, plan_id, code, timeout=0.5)):
            code, out = self.run_cli("plans", "login", "c", stdin="good-code\n")
        self.assertEqual(code, 1)
        self.assertTrue(out.endswith(
            "Relay can't confirm the sign-in from an SSH session, as macOS keeps the login keychain from it there. "
            "Claude Code hadn't finished yet.\n"
            "Relay Host checks it within 10 minutes, and the panel and python3 -m Host plans show it then.\n"), out)
        self.assertNotIn("good-code", out)
        self.assertNothingRead()

    def test_a_move_over_ssh_goes_by_relay_hosts_record(self):
        code, out = self.run_cli("transfer", "b")
        self.assertEqual(code, 0)
        self.assertIn("Moved to Plan B", out)
        self.assertNothingRead()

    def test_a_command_over_ssh_never_starts_relays_tmux_server(self):   # E4 (hunt 2A §4)
        # The mini restarted and nobody has logged in at it yet, so Relay Host hasn't started its tmux server. One
        # started from SSH would run every program Relay starts in the SSH session, where Claude Code can't read the
        # sign-ins, and Relay Host would keep it.
        host_fakes.end_tmux(Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin))
        self.db.upsert("sessions", {"id": "7f3c9a1e-resumed", "plan": "a", "state": "parked", "remote": "window",
                                    "cwd": str(self.cfg.test_tmp), "created": 1.0, "updated": 1.0})
        from Host import daemon
        app = daemon.HostApp(self.cfg, command=True)
        app.updater.fetch = host_fakes.ReleaseServer(self.cfg, "2.1.340")
        app.updater.check = host_fakes.FakeCheck()
        with mock.patch.object(cli, "_app", return_value=app):
            for argv in (("resume", "7f3c9a1e"), ("transfer", "b"), ("plans", "login", "a"), ("claude", "check")):
                with self.subTest(argv=argv):
                    self.assertEqual(self.run_cli(*argv), (1, NOT_RUNNING + "\n"))
        self.assertNotEqual(Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin)._run(
            "list-sessions", check=False).returncode, 0)  # still no tmux server
        self.assertEqual(self.db.get("sessions", "7f3c9a1e-resumed")["state"], "parked")
        self.assertEqual((self.db.setting("current_plan"), app.updater.check.runs), ("a", []))
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_serve_over_ssh_never_starts_relays_tmux_server(self):   # fix wave E review, minor 8
        # `python3 -m Host serve` typed over SSH before anyone has logged in at the mini: a host that started Relay's
        # tmux server there would run every program it starts in the SSH session too.
        host_fakes.end_tmux(Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin))
        from Host import daemon
        with mock.patch("logging.basicConfig"), mock.patch.object(daemon.signal, "signal"), \
                mock.patch.object(daemon.HostApp, "start_api"), mock.patch.object(daemon.HostApp, "loop"):
            self.assertEqual(self.run_cli("serve"), (1, NOT_RUNNING + "\n"))  # serve's start, its loop left out
        self.assertNotEqual(Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin)._run(
            "list-sessions", check=False).returncode, 0)  # still no tmux server
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_resume_and_claude_over_ssh_never_read_a_sign_in(self):
        self.db.upsert("sessions", {"id": "7f3c9a1e-resumed", "plan": "a", "state": "parked",
                                    "cwd": str(self.cfg.test_tmp), "created": 1.0, "updated": 1.0,
                                    "transcript": str(host_fakes.transcript_of(self.cfg, "7f3c9a1e-resumed"))})
        self.assertEqual(self.run_cli("resume", "7f3c9a1e")[0], 0)
        host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"), message="the session never started")
        from Host import daemon
        app = daemon.HostApp(self.cfg, command=True)
        app.updater.fetch = host_fakes.ReleaseServer(self.cfg, "2.1.340")
        app.updater.check = host_fakes.FakeCheck()
        self.cfg.claude_bin = str(host_fakes.install_claude(self.cfg, "2.1.332"))
        app.updater.adopt()
        with mock.patch.object(cli, "_app", return_value=app):
            self.assertEqual(self.run_cli("claude", "check")[0], 0)
            self.assertEqual(self.run_cli("claude", "use", "2.1.332")[0], 0)
        self.assertNothingRead()


if __name__ == "__main__":
    unittest.main()
