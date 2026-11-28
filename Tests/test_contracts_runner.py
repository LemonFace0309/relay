import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import c6_background_signin, claude, report, run
from Contracts.sandbox import make_plan, make_sandbox
from Contracts.tmux_session import Tmux

LOCK_AT_IMPORT = run.LOCK_PATH  # before setUp points it at a temporary folder


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="relay-runner-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "sandbox"
        self.out = self.tmp / "results"
        sb = make_sandbox(self.root)
        self.plan_a = make_plan(sb, "a")
        self.plan_b = make_plan(sb, "b")
        self.ctx = report.Context(sandbox=sb, tmux=Tmux(), plans={"a": self.plan_a, "b": self.plan_b})
        lock = mock.patch.object(run, "LOCK_PATH", self.tmp / "run.lock")
        lock.start()
        self.addCleanup(lock.stop)

    @contextlib.contextmanager
    def signed_in(self, versions=("9.9.9",)):
        """Signed-in plans and a fake claude whose --version reports each of versions in turn, then the last."""
        remaining = list(versions)

        def version(*args):
            return remaining.pop(0) if len(remaining) > 1 else remaining[0]
        with mock.patch.object(claude, "auth_status", return_value={"loggedIn": True}), \
             mock.patch.object(run, "tmux_version", return_value=(3, 5)), \
             mock.patch.object(claude, "claude_bin", return_value="/usr/bin/true"), \
             mock.patch.object(claude, "claude_version", side_effect=version), \
             mock.patch.object(run, "write_results", return_value=(self.out / "9.9.9.json", [])) as write, \
             mock.patch.object(run, "cleanup_agent") as agent, \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield types.SimpleNamespace(write=write, agent=agent)

    def test_preflight_reports_signin_commands(self):
        with mock.patch.object(claude, "auth_status", side_effect=lambda p: {"loggedIn": p == self.plan_a}):
            problems = run.preflight({"a": self.plan_a, "b": self.plan_b})
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("Plan b isn't signed in. Run: CLAUDE_CONFIG_DIR="))
        self.assertTrue(problems[0].endswith("auth login --claudeai"))

    def test_pin_problem_names_a_missing_binary(self):
        missing = str(self.tmp / "no-such-claude")
        self.assertEqual(claude.pin_problem(missing),
                         f"RELAY_CLAUDE_BIN is set to {missing}, which isn't an executable file. Fix it or unset it.")

    def test_pin_problem_accepts_an_executable_and_an_unset_variable(self):
        binary = self.tmp / "claude"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        for value in (None, "", str(binary)):
            with self.subTest(value=value):
                self.assertIsNone(claude.pin_problem(value))

    def test_main_refuses_a_bad_pin_before_touching_tmux(self):
        # Otherwise the run would quietly pin the installed claude instead of the candidate.
        with mock.patch.dict(os.environ, {claude.BIN_ENV: str(self.tmp / "no-such-claude")}), \
             mock.patch.object(run, "_cleanup") as cleanup, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            code = run.main(["--check", "--root", str(self.root)])
        self.assertEqual(code, 2)
        cleanup.assert_not_called()
        self.assertIn("RELAY_CLAUDE_BIN is set to", out.getvalue())

    def test_a_second_run_is_refused_while_the_lock_is_held(self):
        # Every run starts by stopping the suite's tmux servers, and setting up the sandbox rewrites the plans'
        # .claude.json: either would break a run in progress.
        with run.run_lock(run.LOCK_PATH), mock.patch.object(run, "_cleanup") as cleanup, \
             mock.patch.object(run, "make_sandbox") as sandbox, contextlib.redirect_stdout(io.StringIO()) as out:
            code = run.main(["--check", "--root", str(self.root)])
        self.assertEqual(code, 2)
        cleanup.assert_not_called()
        sandbox.assert_not_called()
        self.assertIn(f"A contract run is in progress (pid {os.getpid()}). Try again when it finishes.", out.getvalue())

    def test_the_lock_is_where_every_login_finds_it(self):
        # A GUI session and an SSH login get different $TMPDIRs, but the tmux servers they would both stop are the same.
        self.assertEqual(LOCK_AT_IMPORT, Path.home() / "Library" / "Caches" / "relay-contracts.lock")

    def test_a_symlinked_lock_is_refused_cleanly(self):
        run.LOCK_PATH.symlink_to(self.tmp / "elsewhere")
        with mock.patch.object(run, "_cleanup") as cleanup, contextlib.redirect_stdout(io.StringIO()) as out:
            code = run.main(["--check", "--root", str(self.root)])
        self.assertEqual(code, 2)
        cleanup.assert_not_called()
        self.assertIn("Couldn't take the run lock", out.getvalue())
        self.assertFalse((self.tmp / "elsewhere").exists())

    def test_the_lock_is_released_after_main_returns(self):
        with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True):
            self.assertEqual(run.main(["--check", "--root", str(self.root)]), 0)
        with run.run_lock(run.LOCK_PATH):  # raises RunInProgress if main still held it
            pass

    def preflight_with(self, status):
        with mock.patch.object(claude, "auth_status", side_effect=status), \
             mock.patch.object(run, "tmux_version", return_value=(3, 5)), \
             mock.patch.object(claude, "claude_bin", return_value="/usr/bin/true"):
            return run.preflight({"a": self.plan_a, "b": self.plan_b})

    def test_preflight_flags_two_plans_on_one_account(self):
        # The contracts compare two subscriptions; one account twice proves nothing about a switch.
        problems = self.preflight_with(lambda p: {"loggedIn": True, "authMethod": "claude.ai", "email": "same@example.com"})
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("Plans a and b are signed in to the same account."))
        self.assertNotIn("same@example.com", problems[0])

    def test_preflight_accepts_one_email_in_two_organizations(self):
        # A personal plan and a Team seat can share an email; Relay tells accounts apart by email and organization.
        problems = self.preflight_with(lambda p: {"loggedIn": True, "authMethod": "claude.ai", "email": "Same@example.com",
                                                  "orgId": "org-a" if p == self.plan_a else "org-b"})
        self.assertEqual(problems, [])

    def test_preflight_flags_a_non_subscription_login(self):
        problems = self.preflight_with(lambda p: {"loggedIn": True, "email": str(p),
                                                  "authMethod": "api_key" if p == self.plan_b else "claude.ai"})
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("Plan b is signed in with api_key, not a Claude subscription."))

    def test_harness_exception_is_error_not_fail(self):
        with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=mock.Mock(side_effect=RuntimeError("boom")))):
            result = run.run_one("C1", self.ctx)
        self.assertEqual((result.status, result.notes), ("ERROR", "harness error: RuntimeError: boom"))

    def test_contract_fail_is_fail(self):
        fail = report.ContractResult("C1", "FAIL", {"latency": 3.1})
        with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=lambda ctx: fail)):
            self.assertEqual(run.run_one("C1", self.ctx).status, "FAIL")

    def test_recorder_errors_during_a_contract_make_it_error_with_only_new_bytes(self):
        log = self.ctx.sandbox.events / "recorder-errors.log"
        log.write_text("[1.0] hook\nold traceback from an earlier run\n")

        def contract(ctx):
            with open(log, "a") as f:
                f.write("[2.0] hook\nTraceback: KeyError 'questions'\n")
            return report.ContractResult("C1", "FAIL", {"latency": 0.1}, "prompt 1 lost")
        with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=contract)):
            result = run.run_one("C1", self.ctx)
        self.assertEqual(result.status, "ERROR")
        self.assertEqual(result.observed["recorder_errors"], "[2.0] hook\nTraceback: KeyError 'questions'\n")
        self.assertEqual(result.observed["latency"], 0.1)
        self.assertIn("was FAIL: prompt 1 lost", result.notes)

    def test_old_recorder_errors_do_not_touch_a_later_contract(self):
        (self.ctx.sandbox.events / "recorder-errors.log").write_text("[1.0] hook\nold traceback\n")
        ok = report.ContractResult("C1", "PASS", {})
        with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=lambda ctx: ok)):
            result = run.run_one("C1", self.ctx)
        self.assertEqual(result.status, "PASS")
        self.assertNotIn("recorder_errors", result.observed)

    def _assert_cleanup_after_run(self, calls):
        self.assertEqual(len(calls), 5)  # 2 initial kills, run attempt, 2 final kills
        run_at = calls.index(("run", None))
        after = calls[run_at + 1:]
        self.assertEqual(sorted(after), [("kill", "relay-contracts"), ("kill", "relay-contracts-bg")])
        self.assertEqual(len([c for c in calls if c[0] == "kill"]), 4)

    def _recording(self, calls, run_one, on_kill=None):
        def fake_run(cid, ctx):
            calls.append(("run", None))
            return run_one(cid, ctx)

        def fake_kill(t):
            calls.append(("kill", t.socket))
            if on_kill:
                on_kill(calls)
        return mock.patch.object(run, "run_one", side_effect=fake_run), mock.patch.object(
            Tmux, "kill_server", autospec=True, side_effect=fake_kill)

    def test_runner_kills_servers_on_keyboard_interrupt(self):
        calls = []
        def boom(cid, ctx):
            raise KeyboardInterrupt
        p1, p2 = self._recording(calls, boom)
        with self.signed_in(), p1, p2:
            self.assertEqual(run.main(["C1", "--root", str(self.root)]), 130)
        self._assert_cleanup_after_run(calls)

    def test_runner_kills_servers_on_sigterm(self):
        calls = []
        def term(cid, ctx):
            os.kill(os.getpid(), signal.SIGTERM)
        before = signal.getsignal(signal.SIGTERM)
        p1, p2 = self._recording(calls, term)
        with self.signed_in(), p1, p2:
            self.assertEqual(run.main(["C1", "--root", str(self.root)]), 143)
        self._assert_cleanup_after_run(calls)
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_second_signal_during_cleanup_does_not_skip_the_kills(self):
        calls = []
        def boom(cid, ctx):
            raise KeyboardInterrupt

        def second_signals(calls):
            if calls.count(("run", None)) and len([c for c in calls if c[0] == "kill"]) == 3:
                os.kill(os.getpid(), signal.SIGINT)
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGHUP)
        before = {sig: signal.getsignal(sig) for sig in run.CLEANUP_SIGNALS}
        p1, p2 = self._recording(calls, boom, on_kill=second_signals)
        with self.signed_in(), p1, p2:
            self.assertEqual(run.main(["C1", "--root", str(self.root)]), 130)
        self._assert_cleanup_after_run(calls)
        self.assertEqual({sig: signal.getsignal(sig) for sig in run.CLEANUP_SIGNALS}, before)

    def test_signals_are_ignored_while_the_final_kills_run(self):
        seen = []
        def record(t):
            seen.append({sig: signal.getsignal(sig) for sig in run.CLEANUP_SIGNALS})
        with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True, side_effect=record), \
             mock.patch.object(run, "run_one", return_value=report.ContractResult("C1", "PASS", {})):
            run.main(["C1", "--root", str(self.root)])
        self.assertEqual(seen[-2:], [{sig: signal.SIG_IGN for sig in run.CLEANUP_SIGNALS}] * 2)

    def test_main_stops_before_contracts_when_not_signed_in(self):
        out = io.StringIO()
        with self.signed_in(), \
             mock.patch.object(claude, "auth_status", side_effect=lambda p: {"loggedIn": p.name != "b"}), \
             mock.patch.object(Tmux, "kill_server", autospec=True), \
             mock.patch.object(run, "run_one") as run_one, contextlib.redirect_stdout(out):
            self.assertEqual(run.main(["C1", "--root", str(self.root)]), 2)
        line = [l for l in out.getvalue().splitlines() if "Plan b isn't signed in. Run: CLAUDE_CONFIG_DIR=" in l]
        self.assertEqual(len(line), 1)
        self.assertTrue(line[0].endswith("auth login --claudeai"))
        run_one.assert_not_called()

    def test_check_prints_ready(self):
        out = io.StringIO()
        with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True), \
             mock.patch.object(run, "run_one") as run_one, contextlib.redirect_stdout(out):
            self.assertEqual(run.main(["--check", "--root", str(self.root)]), 0)
        self.assertIn("Ready", out.getvalue())
        run_one.assert_not_called()

    def test_main_pins_the_claude_binary_for_the_run(self):
        seen = []
        def contract(cid, ctx):
            seen.append((os.environ.get(claude.BIN_ENV), ctx.claude_bin, ctx.claude_version))
            return report.ContractResult(cid, "PASS", {})
        # A real executable that isn't the pinned one: the run uses the pin, then puts this value back.
        with mock.patch.dict(os.environ, {claude.BIN_ENV: "/bin/echo"}), self.signed_in(), \
             mock.patch.object(Tmux, "kill_server", autospec=True), mock.patch.object(run, "run_one", side_effect=contract):
            self.assertEqual(run.main(["C1", "C3", "--root", str(self.root)]), 0)
            self.assertEqual(os.environ[claude.BIN_ENV], "/bin/echo")
        self.assertEqual(seen, [("/usr/bin/true", "/usr/bin/true", "9.9.9")] * 2)

    def test_version_change_during_the_run_makes_every_result_error(self):
        with self.signed_in(versions=("9.9.9", "9.9.10")) as m, mock.patch.object(Tmux, "kill_server", autospec=True), \
             mock.patch.object(run, "run_one", side_effect=lambda cid, ctx: report.ContractResult(cid, "PASS", {})):
            self.assertEqual(run.main(["C1", "C3", "--root", str(self.root)]), 1)
        results, version = m.write.call_args[0][:2]
        self.assertEqual(version, "9.9.9")
        self.assertEqual([r.status for r in results], ["ERROR", "ERROR"])
        self.assertIn("changed from 9.9.9 to 9.9.10", results[0].notes)
        self.assertEqual(results[0].observed["status_before_version_check"], "PASS")

    def test_incomplete_is_shown_and_counts_as_not_passing(self):
        out = io.StringIO()
        with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True), \
             mock.patch.object(run, "run_one", return_value=report.ContractResult("C2", "INCOMPLETE", {}, "held 30s")), \
             contextlib.redirect_stdout(out):
            self.assertEqual(run.main(["C2", "--root", str(self.root)]), 1)
        self.assertIn("C2   INCOMPLETE held 30s", out.getvalue())

    def test_launch_agent_is_cleared_at_start_and_on_exit(self):
        calls = []
        with self.signed_in() as m, \
             mock.patch.object(Tmux, "kill_server", autospec=True, side_effect=lambda t: calls.append("kill")), \
             mock.patch.object(run, "run_one", side_effect=lambda cid, ctx: calls.append("run") or report.ContractResult(cid, "PASS", {})):
            m.agent.side_effect = lambda root: calls.append(("agent", root))
            run.main(["C1", "--root", str(self.root)])
        agent = ("agent", self.root)
        self.assertEqual(calls, ["kill", "kill", agent, "run", "kill", "kill", agent])

    def test_claude_version_runs_under_env_i(self):
        seen = []
        def fake(argv, **kw):
            seen.append(argv)
            return types.SimpleNamespace(stdout="2.1.319 (Claude Code)\n")
        with mock.patch.object(claude.subprocess, "run", side_effect=fake):
            version = claude.claude_version("/usr/bin/true")
        self.assertEqual(version, "2.1.319")
        argv = seen[0]
        self.assertEqual(argv[:2], ["/usr/bin/env", "-i"])
        keys = [a.split("=", 1)[0] for a in argv[2:] if "=" in a and not a.startswith("/")]
        self.assertTrue(keys)
        self.assertTrue(set(keys) <= set(claude.ENV_KEEP) | {"TERM", "DISABLE_AUTOUPDATER"})

    def test_base_env_disables_autoupdater(self):
        self.assertEqual(claude.base_env()["DISABLE_AUTOUPDATER"], "1")

    def test_a_clean_env_command_carries_only_the_environment_its_given(self):
        self.assertEqual(claude.clean_env_command({"HOME": "/Users/charles", "TERM": "xterm-256color"},
                                                  "/opt/claude", ["auth", "status", "--json"]),
                         ["/usr/bin/env", "-i", "HOME=/Users/charles", "TERM=xterm-256color", "/opt/claude", "auth",
                          "status", "--json"])
        self.assertEqual(claude.clean_env_command({}, "/opt/claude", []), ["/usr/bin/env", "-i", "/opt/claude"])

    def test_runner_clears_previous_server(self):
        calls = []
        with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True, side_effect=lambda t: calls.append("kill")), \
             mock.patch.object(run, "run_one", side_effect=lambda cid, ctx: calls.append("run") or report.ContractResult(cid, "PASS", {})):
            run.main(["C1", "--root", str(self.root)])
        self.assertEqual(calls[:3], ["kill", "kill", "run"])

    def test_write_results_merges_by_id(self):
        report.write_results([report.ContractResult("C1", "PASS", {})], "9.9.9", self.out)
        report.write_results([report.ContractResult("C2", "FAIL", {})], "9.9.9", self.out)
        path, kept = report.write_results([report.ContractResult("C1", "FAIL", {})], "9.9.9", self.out)
        data = json.loads(path.read_text())
        self.assertEqual({k: v["status"] for k, v in data["results"].items()}, {"C1": "FAIL", "C2": "FAIL"})
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].startswith("C1: this run's FAIL replaces the PASS from "))
        self.assertTrue(all(v["ranAt"] for v in data["results"].values()))

    def test_undecided_result_never_replaces_a_decided_one(self):
        report.write_results([report.ContractResult("C2", "PASS", {"hold_target": 600})], "9.9.9", self.out)
        path, kept = report.write_results([report.ContractResult("C2", "INCOMPLETE", {"hold_target": 30}),
                                           report.ContractResult("C4", "ERROR", {})], "9.9.9", self.out)
        data = json.loads(path.read_text())
        self.assertEqual(data["results"]["C2"]["observed"], {"hold_target": 600})
        self.assertEqual(data["undecided"]["C2"]["observed"], {"hold_target": 30})
        self.assertEqual(data["results"]["C4"]["status"], "ERROR")  # nothing decided to protect
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].startswith("C2: this run's INCOMPLETE"))
        path, kept = report.write_results([report.ContractResult("C2", "ERROR", {})], "9.9.9", self.out)
        self.assertEqual(json.loads(path.read_text())["results"]["C2"]["status"], "PASS")
        path, kept = report.write_results([report.ContractResult("C2", "FAIL", {"hold_target": 600})], "9.9.9", self.out)
        data = json.loads(path.read_text())
        self.assertEqual(data["results"]["C2"]["status"], "FAIL")
        self.assertNotIn("undecided", data)

    def test_a_decided_result_replacing_another_is_announced(self):
        path, _ = report.write_results([report.ContractResult("C4", "PASS", {})], "9.9.9", self.out)
        ran_at = json.loads(path.read_text())["results"]["C4"]["ranAt"]
        _, kept = report.write_results([report.ContractResult("C4", "FAIL", {})], "9.9.9", self.out)
        self.assertEqual(kept, [f"C4: this run's FAIL replaces the PASS from {ran_at}."])

    def test_a_first_result_is_not_announced(self):
        _, kept = report.write_results([report.ContractResult("C4", "PASS", {})], "9.9.9", self.out)
        self.assertEqual(kept, [])

    def test_write_results_redacts_emails(self):
        report.write_results([report.ContractResult("C1", "PASS", {"who": ["x", {"e": "mail someone@example.com now"}]},
                                                    "note someone@example.com")], "9.9.9", self.out)
        path, _ = report.write_results([report.ContractResult("C2", "INCOMPLETE", {"e": "someone@example.com"})],
                                       "9.9.9", self.out)
        text = path.read_text()
        self.assertIn("[email]", text)
        self.assertNotIn("someone@example.com", text)


class LaunchAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="relay-agent-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "bg").mkdir()

    def test_plist_lives_in_the_sandbox_and_pins_the_binary(self):
        path = c6_background_signin.plist_path(self.tmp)
        self.assertEqual(path.parent, self.tmp / "bg")
        self.assertNotIn("LaunchAgents", str(path))
        data = c6_background_signin._plist(self.tmp, self.tmp / "bg", "/pinned/claude")
        self.assertEqual(data["EnvironmentVariables"][claude.BIN_ENV], "/pinned/claude")
        self.assertEqual(plistlib.loads(plistlib.dumps(data))["ProgramArguments"][-1], str(self.tmp))

    def test_cleanup_boots_out_and_removes_both_plists(self):
        legacy = self.tmp / "LaunchAgents" / "dev.relay.contracts.plist"
        legacy.parent.mkdir()
        legacy.write_text("old")
        current = c6_background_signin.plist_path(self.tmp)
        current.write_text("new")
        with mock.patch.object(c6_background_signin, "LEGACY_PLIST", legacy), \
             mock.patch.object(c6_background_signin, "_launchctl") as launchctl:
            c6_background_signin.cleanup_agent(self.tmp)
            c6_background_signin.cleanup_agent(self.tmp)  # nothing left: still fine
        self.assertFalse(legacy.exists() or current.exists())
        self.assertEqual(launchctl.call_args[0][0], "bootout")
        self.assertTrue(launchctl.call_args[0][1].endswith("/dev.relay.contracts"))


if __name__ == "__main__":
    unittest.main()
