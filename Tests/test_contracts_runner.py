import contextlib
import io
import json
from pathlib import Path
import shutil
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

    def test_runner_kills_servers_on_keyboard_interrupt(self):
        with self.signed_in(), mock.patch.object(run, "run_one", side_effect=KeyboardInterrupt), mock.patch.object(Tmux, "kill_server", autospec=True) as kill:
            self.assertEqual(run.main(["C1", "--root", str(self.root)]), 130)
        self.assertEqual({c.args[0].socket for c in kill.call_args_list[-2:]}, {"relay-contracts", "relay-contracts-bg"})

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


if __name__ == "__main__":
    unittest.main()
