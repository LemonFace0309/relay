import contextlib
import io
import json
import os
from pathlib import Path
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
from Contracts import claude, report, run
from Contracts.sandbox import make_plan, make_sandbox
from Contracts.tmux_session import Tmux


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

    @contextlib.contextmanager
    def signed_in(self):
        with mock.patch.object(claude, "auth_status", return_value={"loggedIn": True}), \
             mock.patch.object(run, "tmux_version", return_value=(3, 5)), \
             mock.patch.object(claude, "claude_bin", return_value="/usr/bin/true"), \
             mock.patch.object(claude, "claude_version", return_value="9.9.9"), \
             mock.patch.object(run, "write_results", return_value=self.out / "9.9.9.json"), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield

    def test_preflight_reports_signin_commands(self):
        with mock.patch.object(claude, "auth_status", side_effect=lambda p: {"loggedIn": p == self.plan_a}):
            problems = run.preflight({"a": self.plan_a, "b": self.plan_b})
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("Plan b isn't signed in. Run: CLAUDE_CONFIG_DIR="))
        self.assertTrue(problems[0].endswith("auth login --claudeai"))

    def test_harness_exception_is_error_not_fail(self):
        with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=mock.Mock(side_effect=RuntimeError("boom")))):
            result = run.run_one("C1", self.ctx)
        self.assertEqual((result.status, result.notes), ("ERROR", "harness error: RuntimeError: boom"))

    def test_contract_fail_is_fail(self):
        fail = report.ContractResult("C1", "FAIL", {"latency": 3.1})
        with mock.patch.object(run.importlib, "import_module", return_value=types.SimpleNamespace(run=lambda ctx: fail)):
            self.assertEqual(run.run_one("C1", self.ctx).status, "FAIL")

    def _assert_cleanup_after_run(self, calls):
        self.assertEqual(len(calls), 5)  # 2 initial kills, run attempt, 2 final kills
        run_at = calls.index(("run", None))
        after = calls[run_at + 1:]
        self.assertEqual(sorted(after), [("kill", "relay-contracts"), ("kill", "relay-contracts-bg")])
        self.assertEqual(len([c for c in calls if c[0] == "kill"]), 4)

    def _recording(self, calls, run_one):
        def fake_run(cid, ctx):
            calls.append(("run", None))
            return run_one(cid, ctx)
        return mock.patch.object(run, "run_one", side_effect=fake_run), mock.patch.object(
            Tmux, "kill_server", autospec=True, side_effect=lambda t: calls.append(("kill", t.socket)))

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

    def test_runner_clears_previous_server(self):
        calls = []
        with self.signed_in(), mock.patch.object(Tmux, "kill_server", autospec=True, side_effect=lambda t: calls.append("kill")), \
             mock.patch.object(run, "run_one", side_effect=lambda cid, ctx: calls.append("run") or report.ContractResult(cid, "PASS", {})):
            run.main(["C1", "--root", str(self.root)])
        self.assertEqual(calls[:3], ["kill", "kill", "run"])

    def test_write_results_merges_by_id(self):
        report.write_results([report.ContractResult("C1", "PASS", {})], "9.9.9", self.out)
        report.write_results([report.ContractResult("C2", "FAIL", {})], "9.9.9", self.out)
        path = report.write_results([report.ContractResult("C1", "FAIL", {})], "9.9.9", self.out)
        data = json.loads(path.read_text())["results"]
        self.assertEqual({k: v["status"] for k, v in data.items()}, {"C1": "FAIL", "C2": "FAIL"})

    def test_write_results_redacts_emails(self):
        report.write_results([report.ContractResult("C1", "PASS", {"who": ["x", {"e": "mail someone@example.com now"}]},
                                                    "note someone@example.com")], "9.9.9", self.out)
        path = report.write_results([report.ContractResult("C2", "PASS", {})], "9.9.9", self.out)
        text = path.read_text()
        self.assertIn("[email]", text)
        self.assertNotIn("someone@example.com", text)


if __name__ == "__main__":
    unittest.main()
