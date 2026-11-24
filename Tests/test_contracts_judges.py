"""How each contract turns what it observed into PASS, FAIL, INCOMPLETE or ERROR.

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
from Contracts import (background_probe, c1_prompt_delivery, c2_approvals, c3_live_progress, c4_cross_plan_resume,
                       c5_usage_signal, c6_background_signin)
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
        self.assertEqual(c2_approvals.judge(observed("C2")), ("PASS", ""))
        self.assertEqual(c4_cross_plan_resume.judge(observed("C4")),
                         ("FAIL", "connectors_match is false (a: 25, b: 2); no todo tool ran; todos untested"))
        self.assertEqual(c6_background_signin.judge(observed("C6")), ("PASS", ""))
        for contract, module in (("C1", c1_prompt_delivery), ("C3", c3_live_progress), ("C5", c5_usage_signal)):
            with self.subTest(contract=contract):
                # The same status and notes the inline rules gave that run.
                self.assertEqual(module.judge(observed(contract)),
                                 (FIXTURES["statuses"][contract], FIXTURES["_notes"][contract]))
        self.assertEqual(FIXTURES["statuses"], {"C1": "FAIL", "C2": "PASS", "C3": "PASS", "C4": "FAIL", "C5": "FAIL",
                                                "C6": "PASS"})


class C1Tests(unittest.TestCase):
    def prompts(self, **changes):
        """The 2.1.330 prompts, every one exact, with changes applied to prompt 1."""
        prompts = copy.deepcopy(FIXTURES["C1"]["prompts"])
        for entry in prompts:
            entry["exact"] = True
        prompts[0].update(changes)
        return prompts

    def test_c1_judge_passes_exact_quick_single_submits(self):
        self.assertEqual(c1_prompt_delivery.judge(observed("C1", prompts=self.prompts())), ("PASS", ""))

    def test_c1_judge_fails_a_lost_prompt(self):
        self.assertEqual(c1_prompt_delivery.judge(observed("C1", stopped={"prompt": 2, "missing": "UserPromptSubmit"})),
                         ("FAIL", "prompt 2: UserPromptSubmit not seen within 10s"))

    def test_c1_judge_errors_when_stop_never_came(self):
        self.assertEqual(c1_prompt_delivery.judge(observed("C1", stopped={"prompt": 3, "missing": "Stop"})),
                         ("ERROR", "prompt 3: Stop not seen within 180s"))
        self.assertEqual(c1_prompt_delivery.judge(observed("C1", stopped={"missing": "SessionStart"})),
                         ("ERROR", "SessionStart not seen within 90s"))

    def test_c1_judge_fails_a_slow_or_repeated_submit(self):
        self.assertEqual(c1_prompt_delivery.judge(observed("C1", prompts=self.prompts(latency=3.0))),
                         ("FAIL", "prompt 1 took 3.0s"))
        self.assertEqual(c1_prompt_delivery.judge(observed("C1", prompts=self.prompts(submits=2))),
                         ("FAIL", "prompt 1 was submitted 2 times"))


class C3Tests(unittest.TestCase):
    LATE = "tool_result/final transcript line missing or over 1s after its hook"

    def test_c3_judge_passes_full_coverage_within_a_second(self):
        self.assertEqual(c3_live_progress.judge(observed("C3")), ("PASS", ""))

    def test_c3_judge_fails_missing_hooks(self):
        one = observed("C3")["pre"][:1]
        self.assertEqual(c3_live_progress.judge(observed("C3", pre=one)), ("FAIL", "hook coverage incomplete"))

    def test_c3_judge_fails_a_slow_transcript(self):
        self.assertEqual(c3_live_progress.judge(observed("C3", result_lags=[0.2, 1.5])), ("FAIL", self.LATE))
        self.assertEqual(c3_live_progress.judge(observed("C3", final_lag=None)), ("FAIL", self.LATE))

    def test_c3_judge_errors_on_a_transcript_it_cannot_read(self):
        # The harness can't tell when lines were written if it can't read them: that's not a finding about Claude.
        status, notes = c3_live_progress.judge(observed("C3", transcript_unparsed=3))
        self.assertEqual(status, "ERROR")
        self.assertIn("format", notes)
        status, notes = c3_live_progress.judge(observed("C3", prompt_line_found=False))
        self.assertEqual(status, "ERROR")
        self.assertIn("format", notes)

    def test_c3_judge_errors_when_the_session_stopped_early(self):
        self.assertEqual(c3_live_progress.judge({"stopped": {"missing": "Stop"}}), ("ERROR", "Stop not seen within 180s"))


class C5Tests(unittest.TestCase):
    def test_c5_judge_passes_when_both_plans_report_both_windows(self):
        both = {**observed("C5")["a"], "complete": True, "five_hour_seen": True}
        self.assertEqual(c5_usage_signal.judge(observed("C5", a=both)), ("PASS", c5_usage_signal.NOTE))

    def test_c5_judge_fails_an_incomplete_plan(self):
        self.assertEqual(c5_usage_signal.judge(observed("C5"))[0], "FAIL")

    def test_c5_judge_errors_on_a_harness_error(self):
        self.assertEqual(c5_usage_signal.judge({"error": "plan a: SessionStart not seen within 90s"}),
                         ("ERROR", "plan a: SessionStart not seen within 90s"))


class C2Tests(unittest.TestCase):
    def test_short_hold_is_incomplete(self):
        status, notes = c2_approvals.judge(observed("C2", hold_target=30, held_seconds=30.0))
        self.assertEqual(status, "INCOMPLETE")
        self.assertEqual(notes, "held 30s, under the 600s the criterion needs; run with --long")

    def test_question_tool_not_used_is_incomplete(self):
        status, notes = c2_approvals.judge(observed("C2", question_tool_used=False, question_answered=False))
        self.assertEqual((status, notes), ("INCOMPLETE", "AskUserQuestion was not used; questions untested"))

    def test_plan_tool_not_used_is_incomplete_even_if_the_file_appeared(self):
        status, notes = c2_approvals.judge(observed("C2", plan_tool_used=False, plan_approved=True))
        self.assertEqual((status, notes), ("INCOMPLETE", "ExitPlanMode was not used; plan approval untested"))

    def test_a_missed_criterion_beats_an_untested_one(self):
        status, notes = c2_approvals.judge(observed("C2", hold_target=30, held_seconds=30.0, denied_ok=False))
        self.assertEqual(status, "FAIL")
        self.assertEqual(notes, "denied command ran; held 30s, under the 600s the criterion needs; run with --long")

    def test_question_used_but_not_answered_fails(self):
        self.assertEqual(c2_approvals.judge(observed("C2", question_answered=False)), ("FAIL", "question not answered"))

    def test_plan_or_question_through_permission_request_fails(self):
        for tool in ("ExitPlanMode", "AskUserQuestion"):
            requests = FIXTURES["C2"]["permission_requests"] + [
                {"session": "plan", "tool": tool, "target": None, "decision": "deny", "message": "x"}]
            with self.subTest(tool=tool):
                status, notes = c2_approvals.judge(observed("C2", permission_requests=requests))
                self.assertEqual((status, notes),
                                 ("FAIL", f"{tool} raised a PermissionRequest; it must go through PreToolUse"))


class C4Tests(unittest.TestCase):
    def test_no_todo_tool_is_incomplete(self):
        status, notes = c4_cross_plan_resume.judge(observed("C4", connectors_match=True))
        self.assertEqual((status, notes), ("INCOMPLETE", "no todo tool ran; todos untested"))

    def test_todos_tested_and_kept_pass(self):
        data = observed("C4", connectors_match=True, todo_created=True, todo_kept=True)
        self.assertEqual(c4_cross_plan_resume.judge(data), ("PASS", ""))

    def test_todo_created_but_lost_fails(self):
        data = observed("C4", connectors_match=True, todo_created=True, todo_kept=False)
        self.assertEqual(c4_cross_plan_resume.judge(data), ("FAIL", "todo_kept is false"))

    def test_edits_record_a_refused_link_and_where_the_edit_landed(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        link, home = "/sb/relay/profiles/a/CLAUDE.md", "/sb/home/CLAUDE.md"
        rows = [(1.0, "PreToolUse", {"tool_name": "Edit", "tool_use_id": "u1", "tool_input": {"file_path": link}}),
                (1.1, "PostToolUseFailure", {"tool_name": "Edit", "tool_use_id": "u1",
                                             "error": "Refusing to write: it is a symbolic link."}),
                (2.0, "PreToolUse", {"tool_name": "Bash", "tool_use_id": "u2", "tool_input": {"command": "readlink"}}),
                (3.0, "PreToolUse", {"tool_name": "Edit", "tool_use_id": "u3", "tool_input": {"file_path": home}}),
                (3.1, "PostToolUse", {"tool_name": "Edit", "tool_use_id": "u3", "tool_input": {"file_path": home}})]
        events = tmp / "s.jsonl"
        events.write_text("".join(json.dumps({"t": t, "kind": "hook", "event": e, "data": d}) + "\n" for t, e, d in rows))
        self.assertEqual(c4_cross_plan_resume._edits(events, 0.5, 4.0, link), {
            "edit_attempts": [{"tool": "Edit", "path": link, "result": "failed"},
                              {"tool": "Edit", "path": home, "result": "ok"}],
            "edit_link_attempted": True, "edit_refused_link": True,
            "edit_refusal": "Refusing to write: it is a symbolic link.", "edit_refusal_source": "PostToolUseFailure",
            "edit_final_path": home})

    def test_c4_reads_the_refusal_from_the_transcript(self):
        # Claude Code 2.1.330 sends no PostToolUseFailure when Edit refuses a symbolic link.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        link = "/sb/relay/profiles/a/CLAUDE.md"
        events = tmp / "s.jsonl"
        events.write_text(json.dumps({"t": 1.0, "kind": "hook", "event": "PreToolUse", "data": {
            "tool_name": "Edit", "tool_use_id": "u1", "tool_input": {"file_path": link}}}) + "\n")
        transcript = tmp / "t.jsonl"
        refusal = "<tool_use_error>Refusing to edit a symbolic link</tool_use_error>"
        transcript.write_text("\n".join(json.dumps(row) for row in (
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u1", "name": "Edit"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u1", "is_error": True,
                                                      "content": refusal}]}})) + "\n")
        edits = c4_cross_plan_resume._edits(events, 0.5, 4.0, link, transcript)
        self.assertEqual((edits["edit_refusal"], edits["edit_refusal_source"]), (refusal, "transcript"))

    def test_c4_clears_its_old_markers(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        shared = tmp / "CLAUDE.md"
        shared.write_text("# Notes\nrelay-contract-c4-1a2b3c4d\nKeep this line.\nrelay-contract-c4-5e6f7a8b\n")
        c4_cross_plan_resume._clear_markers(shared)
        self.assertEqual(shared.read_text(), "# Notes\nKeep this line.\n")
        c4_cross_plan_resume._clear_markers(tmp / "missing.md")

    def test_c4_refusal_is_none_without_an_error_result(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        transcript = tmp / "t.jsonl"
        transcript.write_text(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "u1", "content": "edited"}]}}) + "\n")
        for path, tool_use_id in ((transcript, "u1"), (transcript, "u9"), (tmp / "missing.jsonl", "u1"), (None, "u1")):
            with self.subTest(path=path, tool_use_id=tool_use_id):
                self.assertIsNone(c4_cross_plan_resume._refusal_from_transcript(path, tool_use_id))


class C6LogTests(unittest.TestCase):
    def test_c6_resets_the_probe_log(self):
        # C6 reports the log's tail: an earlier run's output there would read as this run's.
        bg = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, bg, True)
        (bg / "probe.log").write_text("an earlier run's output\n")
        c6_background_signin._reset_probe_log(bg)
        self.assertEqual((bg / "probe.log").read_text(), "")
        (bg / "probe.log").unlink()
        c6_background_signin._reset_probe_log(bg)
        self.assertEqual((bg / "probe.log").read_text(), "")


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


class C1WrapperTests(unittest.TestCase):
    PROMPT = c1_prompt_delivery.PROMPTS[-1]

    def test_the_2_1_330_wrapper_keeps_the_text_exact(self):
        received = f'\n\n<pasted_content id="a0d9">\n{self.PROMPT}\n</pasted_content id="a0d9">\n'
        self.assertEqual(len(received), 10092)  # received_chars in the 2.1.330 results
        self.assertEqual(c1_prompt_delivery.wrapper(self.PROMPT, received), {
            "inner_exact": True, "wrapper_prefix": '\n\n<pasted_content id="a0d9">\n',
            "wrapper_suffix": '\n</pasted_content id="a0d9">\n', "strip_rule_ok": True})

    def test_a_closing_tag_without_the_id_breaks_the_strip_rule(self):
        received = f'\n\n<pasted_content id="a0d9">\n{self.PROMPT}\n</pasted_content>\n'
        result = c1_prompt_delivery.wrapper(self.PROMPT, received)
        self.assertTrue(result["inner_exact"])
        self.assertFalse(result["strip_rule_ok"])

    def test_damaged_text_is_not_exact(self):
        received = f'\n\n<pasted_content id="a0d9">\n{self.PROMPT[:-1]}\n</pasted_content id="a0d9">\n'
        self.assertEqual(c1_prompt_delivery.wrapper(self.PROMPT, received),
                         {"inner_exact": False, "wrapper_prefix": None, "wrapper_suffix": None,
                          "strip_rule_ok": False})

    def test_an_exact_prompt_has_no_wrapper(self):
        self.assertEqual(c1_prompt_delivery.wrapper("hi", "hi"),
                         {"inner_exact": True, "wrapper_prefix": "", "wrapper_suffix": "", "strip_rule_ok": True})


if __name__ == "__main__":
    unittest.main()
