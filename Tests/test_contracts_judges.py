"""How C6 turns what it observed into PASS, FAIL or ERROR, and what the background probe records.

The fixtures are the observed values Claude Code 2.1.330 produced (Tests/fixtures/contracts-2.1.330.json);
each edge case changes only the fields it is about.
"""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import background_probe, c6_background_signin
from Contracts.sandbox import make_plan, make_sandbox

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "contracts-2.1.330.json").read_text())


def observed(contract, **changes):
    data = copy.deepcopy(FIXTURES[contract])
    data.update(changes)
    return data


def plan(contract, plan_id, **changes):
    """The C6 fixture with one plan's summary changed."""
    data = observed(contract)
    data[plan_id] = {**data[plan_id], **changes}
    return data


class FixtureTests(unittest.TestCase):
    def test_2_1_330_values_give_the_recorded_statuses(self):
        self.assertEqual(c6_background_signin.judge(observed("C6")), ("PASS", ""))
        self.assertEqual(FIXTURES["statuses"]["C6"], "PASS")


class C6Tests(unittest.TestCase):
    def test_signed_out_in_the_background_fails(self):
        data = plan("C6", "a", loggedIn=False, loginExpiresAt=None, stopped=False, reply_ok=None,
                    reason="auth status reports loggedIn=False")
        status, notes = c6_background_signin.judge(data)
        self.assertEqual(status, "FAIL")
        self.assertEqual(notes, "plan a: not signed in from the background (auth status reports loggedIn=False); "
                                "plan a: loginExpiresAt missing")

    def test_stop_failure_fails_with_its_type(self):
        data = plan("C6", "b", stopped=False, reply_ok=None, reason="StopFailure", failure="authentication_failed")
        self.assertEqual(c6_background_signin.judge(data),
                         ("FAIL", "plan b: session did not stop (StopFailure: authentication_failed)"))

    def test_keychain_fallback_file_fails(self):
        data = plan("C6", "a", credentials_file=True)
        self.assertEqual(c6_background_signin.judge(data),
                         ("FAIL", "plan a: .credentials.json exists (Keychain not used)"))

    def test_probe_exception_is_error(self):
        status, notes = c6_background_signin.judge(plan("C6", "a", error="CalledProcessError: tmux"))
        self.assertEqual(status, "ERROR")
        self.assertIn("plan a: CalledProcessError: tmux", notes)

    def test_background_on_another_claude_version_is_error(self):
        data = observed("C6", probe={"claudeBin": "/x", "claudeVersion": "2.1.331"})
        status, notes = c6_background_signin.judge(data)
        self.assertEqual(status, "ERROR")
        self.assertIn("ran Claude Code 2.1.331, but this run is 2.1.330", notes)

    def test_missing_probe_output_is_error(self):
        status, notes = c6_background_signin.judge(observed("C6", missing=["b.result.json"]))
        self.assertEqual(status, "ERROR")
        self.assertIn("b.result.json", notes)


class FakeTmux:
    """Writes the hook records a real session would, so the probe's waits see them."""

    def __init__(self, events: Path, end_event: str, end_data: dict):
        self.events, self.end_event, self.end_data = events, end_event, end_data
        self.started, self.stopped = [], []

    def _record(self, event, data):
        with open(self.path, "a") as f:
            f.write(json.dumps({"t": time.time(), "kind": "hook", "event": event, "data": data}) + "\n")

    def start(self, window, argv, cwd):
        self.path = self.events / f"{argv[argv.index('--session-id') + 1]}.jsonl"
        self.started.append(window)
        self._record("SessionStart", {"source": "startup"})

    def paste(self, window, text):
        pass

    def enter(self, window):
        self._record(self.end_event, self.end_data)

    def capture(self, window, lines=200):
        return "pane text"

    def stop(self, window, timeout=10.0):
        self.stopped.append(window)
        return True


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sb = make_sandbox(self.tmp / "root")
        self.plan = make_plan(self.sb, "a")
        self.bg = self.sb.root / "bg"
        self.bg.mkdir()
        for patch in (mock.patch.object(background_probe, "plan_command", side_effect=lambda plan, args: args),
                      mock.patch.object(background_probe.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def probe(self, auth, end_event="Stop", end_data=None):
        tmux = FakeTmux(self.sb.events, end_event, end_data or {"last_assistant_message": "BG"})
        with mock.patch.object(background_probe, "auth_status", return_value=auth):
            background_probe._probe_plan(self.sb, tmux, "a", self.plan, self.bg)
        load = lambda name: json.loads((self.bg / name).read_text())
        return tmux, load("a.auth.json"), load("a.result.json")

    def judged(self, auth, result):
        data = observed("C6")
        data["a"] = c6_background_signin._summary(auth, result)
        return c6_background_signin.judge(data)

    def test_signed_out_skips_the_session_and_fails(self):
        tmux, auth, result = self.probe({"loggedIn": False})
        self.assertEqual(tmux.started, [])
        self.assertEqual(result, {"credentials_file": False, "stopped": False,
                                  "reason": "auth status reports loggedIn=False"})
        self.assertNotIn("error", result)
        self.assertEqual(self.judged(auth, result)[0], "FAIL")

    def test_failed_auth_status_is_a_reason_not_an_error(self):
        tmux, auth, result = self.probe({"loggedIn": False, "error": "TimeoutExpired: auth status"})
        self.assertEqual(result["reason"], "auth status failed: TimeoutExpired: auth status")
        self.assertEqual(auth["statusError"], "TimeoutExpired: auth status")
        self.assertEqual(self.judged(auth, result)[0], "FAIL")

    def test_stop_failure_is_recorded_with_its_type(self):
        signed_in = {"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2026-12-18T19:35:27.379Z"}
        tmux, auth, result = self.probe(signed_in, "StopFailure",
                                        {"error": "authentication_failed", "error_details": "401"})
        self.assertEqual(result, {"credentials_file": False, "stopped": False, "reason": "StopFailure",
                                  "failure": "authentication_failed", "failure_details": "401"})
        self.assertEqual(tmux.stopped, ["bga"])
        self.assertEqual(self.judged(auth, result),
                         ("FAIL", "plan a: session did not stop (StopFailure: authentication_failed)"))

    def test_a_good_session_passes(self):
        signed_in = {"loggedIn": True, "authMethod": "claude.ai", "loginExpiresAt": "2026-12-18T19:35:27.379Z"}
        tmux, auth, result = self.probe(signed_in)
        self.assertEqual(result, {"credentials_file": False, "stopped": True, "reply_ok": True})
        self.assertEqual(self.judged(auth, result), ("PASS", ""))


if __name__ == "__main__":
    unittest.main()
