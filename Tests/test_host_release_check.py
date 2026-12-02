"""The release test (Host.release_check), run against the fake claude in real tmux: a release that does everything
Relay relies on passes, and one that fails at a step is reported at that step, with what didn't happen there."""
import fcntl
import glob
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.tmux_session import TmuxError  # noqa: E402
from Host import processes, release_check  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.overlay import hook_command, rc_settings  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.release_check import (ASK, NAME, RECALL, REMEMBER, RUN, STOP, CheckResult, ReleaseCheck,  # noqa: E402
                                 unread)
from Host.sessions import Sessions, chat_args  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.transcripts import remote_said, reply_blocks, turn_ends, turn_stopped  # noqa: E402
from Host.usage_probe import reader_args  # noqa: E402

SHORT = 3.0  # the step limit for a check meant to fail partway
SID = "0b7a3c1e-2d4f-4a6b-8c9d-0e1f2a3b4c5d"


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class ReadingTests(unittest.TestCase):
    def test_a_reply_is_what_claude_wrote_after_the_prompt_until_something_else_was_asked(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "transcript.jsonl"
        lines = [{"type": "user", "message": {"role": "user", "content": "Remember this word: plum"}},
                 {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "Noted."}]}},
                 {"type": "assistant", "message": {"content": [{"type": "text", "text": "OK"}]}},
                 {"type": "user", "message": {"role": "user", "content": "What was the word?"}},
                 {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}},
                 {"type": "user", "message": {"content": [{"type": "tool_result", "content": "refused"}]}},
                 {"type": "user", "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}},
                 {"type": "assistant", "message": {"content": [{"type": "text", "text": "after the stop"}]}}]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        self.assertEqual([b["type"] for b in reply_blocks(str(path), "Remember this word: plum")], ["thinking", "text"])
        # A tool's result is part of the reply; the stop mark ends it.
        self.assertEqual([b["type"] for b in reply_blocks(str(path), "What was the word?")], ["tool_use"])
        self.assertEqual(reply_blocks(str(path), "Never asked"), [])

    def test_a_turns_end_is_what_claude_code_records_after_the_reply(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "transcript.jsonl"
        asked = lambda text: {"type": "user", "message": {"role": "user", "content": text}}
        said = lambda text: {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
        noted = lambda subtype: {"type": "system", "subtype": subtype, "isMeta": False}
        write = lambda *lines: path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        write(asked("Remember plum"), noted("api_retry"), said("OK"), noted("stop_hook_summary"),
              noted("turn_duration"), asked("What was it?"), noted("turn_duration"))
        self.assertEqual(turn_ends(str(path), "Remember plum"), ["stop_hook_summary", "turn_duration"])
        self.assertEqual(turn_ends(str(path), "What was it?"), [])  # nothing of Claude's yet: no reply to end
        self.assertEqual(turn_ends(str(path), "Never asked"), [])
        # A block of Claude's after them carries the turn on: only what follows the reply's last block counts.
        write(asked("Remember plum"), said("OK"), noted("stop_hook_summary"), said("One more thing"))
        self.assertEqual(turn_ends(str(path), "Remember plum"), [])

    def test_a_transcript_that_cant_be_read_is_nothing_to_sessions_and_an_error_to_the_check(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        unreadable = folder / "transcript.jsonl"
        unreadable.mkdir()  # a read error other than a missing file
        # Sessions read it as nothing written, as before.
        self.assertFalse(turn_stopped(str(unreadable)))
        self.assertEqual(remote_said(str(unreadable), 0), [])
        self.assertEqual(reply_blocks(str(unreadable), "x"), [])
        # The check reads a missing transcript as nothing yet, and any other read error as one.
        self.assertEqual(reply_blocks(str(folder / "missing.jsonl"), "x", strict=True), [])
        for read in (lambda: remote_said(str(unreadable), 0, strict=True),
                     lambda: turn_stopped(str(unreadable), strict=True),
                     lambda: reply_blocks(str(unreadable), "x", strict=True)):
            with self.assertRaises(IsADirectoryError):
                read()

    def test_the_checks_transcript_is_none_until_written_and_an_unreadable_folder_is_an_error(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        plan = {"config": str(folder)}
        self.assertIsNone(ReleaseCheck._transcript(plan, SID))  # no projects folder yet
        (folder / "projects" / "-tmp-check").mkdir(parents=True)
        self.assertIsNone(ReleaseCheck._transcript(plan, SID))
        (folder / "projects" / "-tmp-check" / f"{SID}.jsonl").write_text("")
        self.assertEqual(ReleaseCheck._transcript(plan, SID), str(folder / "projects" / "-tmp-check" / f"{SID}.jsonl"))
        shutil.rmtree(folder / "projects")
        (folder / "projects").write_text("")  # not a folder: an error, not a transcript yet to come
        with self.assertRaises(NotADirectoryError):
            ReleaseCheck._transcript(plan, SID)

    def test_usage_needs_a_reset_time_for_every_window_either_reading_shows(self):
        weekly = {"usedPercentage": 42.0, "resetsAt": 1795773600.0}
        reported = {"fiveHour": None, "sevenDay": {"usedPercentage": 0.0, "resetsAt": None}}
        self.assertEqual(unread(reported, {"fiveHour": None, "sevenDay": weekly}), [])
        self.assertEqual(unread(reported, {"fiveHour": None, "sevenDay": dict(weekly, resetsAt=None)}), ["sevenDay"])
        self.assertEqual(unread(reported, None), ["sevenDay"])
        both = dict(reported, fiveHour={"usedPercentage": 3.0, "resetsAt": None})
        self.assertEqual(unread(both, {"fiveHour": None, "sevenDay": weekly}), ["fiveHour"])
        # A window only /usage shows needs its reset time all the same (Ruling 23).
        session = {"usedPercentage": 3.0, "resetsAt": None}
        self.assertEqual(unread(reported, {"fiveHour": session, "sevenDay": weekly}), ["fiveHour"])


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class ReleaseCheckTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        self.plans.add("a", "A")
        host_fakes.sign_in(self.cfg, "a")
        self.plans.refresh()
        # The release on trial is the fake. Relay's pinned claude isn't there at all, so a launch that took it
        # instead of the release would fail.
        self.release = self.cfg.claude_bin
        self.cfg.claude_bin = str(self.cfg.test_tmp / "pinned" / "claude")
        self.mode()

    def mode(self, **mode):
        """The fake's modes, with each chat told to end running SessionEnd with the reason "other", as Claude Code
        2.1.330 does (Tests/fixtures/host-hooks-2.1.330.jsonl), unless `mode` says otherwise."""
        host_fakes.set_mode(self.cfg, **dict({"end_on_term": "other"}, **mode))

    def second_plan(self, **auth):
        self.plans.add("b", "B")
        host_fakes.sign_in(self.cfg, "b", **auth)
        self.refresh("b")

    def refresh(self, plan_id: str) -> None:
        """Read the plan's sign-in as Relay does, through the fake: the pinned claude isn't there."""
        pinned, self.cfg.claude_bin = self.cfg.claude_bin, self.release
        try:
            self.plans.refresh(plan_id)
        finally:
            self.cfg.claude_bin = pinned

    def run_check(self, timeout: float = 10.0, settle: float = 0.2) -> CheckResult:
        check = ReleaseCheck(self.cfg, self.tmux, self.plans, timeout=timeout)
        check.settle = settle
        return check.run(self.release, "a")

    def check_windows(self) -> list:
        return [name for name in self.tmux.windows() if name.startswith("check-")]

    def transcripts(self) -> list:
        return glob.glob(str(self.cfg.shared_home / "projects" / "*" / "*.jsonl"))

    def test_a_good_build_passes_every_step(self):
        self.second_plan()
        self.assertEqual(self.run_check(), CheckResult(True, None, "The server, chat, move and usage steps passed."))
        check_root, settings = str(self.cfg.check_root), str(self.cfg.check_root / "release-check" / "settings.json")
        plan_a, plan_b = str(self.cfg.plan_dir("a")), str(self.cfg.plan_dir("b"))
        (server,) = host_fakes.calls(self.cfg, "rc-start")
        self.assertEqual(server["argv"], ["remote-control", "--spawn", "same-dir", "--permission-mode",
                                          "bypassPermissions", "--settings", settings,
                                          "--remote-control-session-name-prefix", NAME, "--no-create-session-in-dir"])
        self.assertEqual((server["cwd"], server["env"]["CLAUDE_CONFIG_DIR"]), (check_root, plan_a))
        chat, manual, moved = host_fakes.calls(self.cfg, "session")
        sid = chat["session"]
        # Started as Relay starts its own chats, an effort among the arguments (Host.sessions.chat_args), on Haiku.
        self.assertEqual(chat["argv"], ["--session-id", sid, "--remote-control", NAME, "--name", NAME, "--permission-mode",
                                        "bypassPermissions", "--settings", settings, "--model", "haiku", "--effort",
                                        "low"])
        self.assertEqual(chat["argv"], chat_args(sid, Path(settings), effort="low", new=True, name=NAME,
                                                 model="haiku"))
        # And one in Manual, as Claude's apps can start one: Relay's settings ran its tool as bypass would, and left
        # Claude's question to Charles (Ruling 37).
        self.assertEqual(manual["argv"], chat_args(manual["session"], Path(settings), effort="low", new=True,
                                                   name=NAME, model="haiku", mode="manual"))
        self.assertEqual(host_fakes.calls(self.cfg, "permission-asked"), [])
        self.assertEqual([c["pid"] for c in host_fakes.calls(self.cfg, "tool-allowed")], [chat["pid"], manual["pid"]])
        self.assertEqual([c["pid"] for c in host_fakes.calls(self.cfg, "question-asked")], [manual["pid"]])
        # Resumed as Relay moves a chat: its name comes from its transcript, which its prompt box's top rule shows.
        self.assertEqual(moved["argv"], chat_args(sid, Path(settings), effort="low", model="haiku"))
        self.assertEqual(moved["argv"][:2], ["--resume", sid])
        self.assertEqual([(c["cwd"], c["env"]["CLAUDE_CONFIG_DIR"]) for c in (chat, moved)],
                         [(check_root, plan_a), (check_root, plan_b)])
        # /usage in an idle claude started as the usage probe starts its own, so a release it doesn't start on fails
        # here, rather than every reading after the pin.
        (idle,) = host_fakes.calls(self.cfg, "idle")
        session = idle["argv"][-1]
        self.assertEqual((idle["argv"], idle["cwd"], idle["env"]["CLAUDE_CONFIG_DIR"]),
                         (reader_args(session), check_root, plan_a))
        self.assertEqual(str(uuid.UUID(session)), session)
        # The conversation's code word, a turn stopped once its reply had begun, then the word asked for after the
        # move. Nothing invites Claude to keep the word anywhere but in this conversation.
        remember, stop, run, ask, recall = (c["text"] for c in host_fakes.calls(self.cfg, "prompt"))
        word = re.fullmatch(r"This conversation's code word is ([0-9a-f]{8})\. Reply with just OK\.", remember).group(1)
        self.assertEqual((remember, stop, run, ask, recall), (REMEMBER.format(word=word), STOP, RUN, ASK, RECALL))
        self.assertNotIn(word, recall)
        self.assertEqual([c["pid"] for c in host_fakes.calls(self.cfg, "escape")].count(chat["pid"]), 1)
        self.assertEqual(len(host_fakes.calls(self.cfg, "usage")), 1)
        # Never Relay's: the check's settings are Relay's Remote Control ones, hooks and all, spooling in the check's
        # own folder. Nothing reached Relay's spool.
        self.assertEqual(json.loads(Path(settings).read_text()),
                         rc_settings(self.cfg, root=self.cfg.host / "check-hooks"))
        self.assertEqual(list(self.cfg.spool.iterdir()), [])
        # No chat of the check's stays in the resume lists, and no window of its stays open.
        self.assertEqual(self.transcripts(), [])
        self.assertEqual(self.check_windows(), [])

    def test_the_chat_started_in_manual_is_closed_once_its_step_has_its_answer(self):   # G re-review, Minor
        # Its question waits for Charles, unanswered, as Relay's settings leave Claude's questions to him: its window,
        # and so its session in Claude's apps, ends with the chat step, so the question can't linger there through the
        # move and /usage.
        self.second_plan()
        seen = {}

        def watched(step, original):
            def run(check, run_, deadline):
                seen[step] = self.check_windows()
                return original(check, run_, deadline)
            return run
        with mock.patch.object(ReleaseCheck, "_move", watched("move", ReleaseCheck._move)), \
                mock.patch.object(ReleaseCheck, "_usage", watched("usage", ReleaseCheck._usage)):
            self.assertTrue(self.run_check().passed)
        self.assertEqual(seen, {"move": [], "usage": []})

    def test_a_server_that_never_connects_fails_at_server(self):
        self.mode(rc_never_connects=True)
        started = time.monotonic()
        self.assertEqual(self.run_check(timeout=2.0),
                         CheckResult(False, "server", "The server didn't connect within 2 seconds."))
        self.assertLess(time.monotonic() - started, 10.0)  # its limit, then its stop
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)  # Ctrl-C, as Relay stops its servers
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])  # no step after it was tried

    def test_a_server_that_exits_is_quoted(self):
        self.mode(rc_served_by_app=["check"])
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "server", (
            "The server stopped before it served. Its screen ended: Error: This folder is already served by the "
            "Claude app on this device. Turn Remote Control off for it there first.")))

    def test_a_chat_without_usage_fails_at_chat(self):
        self.mode(no_statusline=True)
        self.assertEqual(self.run_check(timeout=SHORT),
                         CheckResult(False, "chat", "The chat's status line didn't report usage within 3 seconds."))

    def test_the_move_step_is_skipped_with_one_plan(self):
        self.assertEqual(self.run_check(), CheckResult(True, None, (
            "The server, chat and usage steps passed. The move wasn't tried: no other plan is signed in with room.")))
        self.assertEqual([c for c in host_fakes.calls(self.cfg, "session") if "--resume" in c["argv"]], [])

    def test_the_checks_settings_are_relays_own_spooling_in_its_own_folder(self):   # final review I1
        # Its hooks run as Relay's chats' do, so a release that changes what they report fails the check, but they
        # spool where ingest never reads, so Relay never adopts the check's chats.
        check = ReleaseCheck(self.cfg, self.tmux, self.plans)
        later = lambda cfg, root=None, mode=None: dict(rc_settings(cfg, root, mode), spinnerTipsEnabled=False)  # one day's
        with mock.patch.object(release_check, "rc_settings", later):
            settings = check._settings()
        self.assertEqual(settings, later(self.cfg, self.cfg.host / "check-hooks"))
        self.assertEqual(set(settings["hooks"]), {"SessionStart", "UserPromptSubmit", "Stop", "StopFailure",
                                                  "SessionEnd", "PreToolUse"})
        self.assertTrue(all(hook_command(self.cfg, "hook", root=check.records) == group["hooks"][0]["command"]
                            for event, groups in settings["hooks"].items() if event != "PreToolUse"
                            for group in groups))
        self.assertNotIn(self.cfg.check_root, check.records.parents)  # never where the check's chats run

    # What Relay reads of a chat's hooks, which a release could change (final review I1)

    def test_a_release_whose_chats_run_no_hooks_fails_at_chat(self):
        # Relay knows a server's chat only by its SessionStart hook, and its turns only by the others.
        self.mode(no_hooks=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat ran no SessionStart hook within 3 seconds.")))

    def test_a_session_start_that_doesnt_say_what_relay_adopts_a_chat_by_fails_at_chat(self):
        for dropped, said in (("session_id", "didn't name its session"),
                              ("transcript_path", "didn't name a transcript that's there"),
                              ("cwd", "didn't name the folder it runs in")):
            with self.subTest(dropped=dropped):
                self.mode(hook_drops={"SessionStart": [dropped]})
                self.assertEqual(self.run_check(timeout=SHORT),
                                 CheckResult(False, "chat", f"The chat's SessionStart hook {said}."))

    def test_a_prompt_its_hook_doesnt_report_fails_at_chat(self):
        self.mode(hook_drops={"UserPromptSubmit": ["prompt"]})
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat's UserPromptSubmit hook didn't report its first prompt within 3 seconds.")))

    def test_a_release_that_asks_before_a_tool_runs_in_manual_fails_at_chat(self):   # G7, Ruling 37
        # Relay's PreToolUse hook answers every tool call allowed, so a chat Claude's apps start in Manual or Auto runs
        # as in bypass: a release that stops running it, or reads its answer or its matcher otherwise, would have
        # Charles's chats ask on his phone before every tool.
        self.mode(no_hooks=["PreToolUse"])
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Claude Code asked before the Bash tool ran in the chat started in Manual, though Relay's settings answer "
            "every tool call: a chat Claude's apps start in Manual or Auto would ask you before each tool.")))
        self.assertEqual(len(host_fakes.calls(self.cfg, "permission-asked")), 1)

    def test_a_manual_chat_that_runs_in_bypass_proves_nothing_and_fails_at_chat(self):   # G fix round, Minor 5
        # Should rc-settings' default mode outrank --permission-mode, the chat would run in bypass, where tools run
        # anyway: the check couldn't tell Relay's hook works.
        self.mode(permission_mode="bypassPermissions")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat started in Manual ran in bypassPermissions, so the check couldn't prove Relay's settings answer "
            "its tool calls.")))

    def test_a_release_whose_hook_answers_claudes_question_fails_at_chat(self):   # G fix round, Minor 6
        # 2.1.330 also tests a tool's legacy names against a matcher, and takes an allow for a question's answer: a
        # release that gave AskUserQuestion another name would have Relay answer Claude's questions for Charles.
        self.mode(aliases={"AskUserQuestion": ["AskUser"]})
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Relay's settings answered Claude's question for you in the chat started in Manual: a question or a "
            "plan to approve would go on without you.")))
        self.assertEqual(len(host_fakes.calls(self.cfg, "question-answered")), 1)

    def test_claude_not_asking_when_told_to_is_no_verdict_on_the_release(self):   # G fix round, Minor 6
        self.mode(no_ask=True)
        result = self.run_check(timeout=SHORT)
        self.assertEqual(result, CheckResult(False, None, (
            "Relay couldn't run the check, as Claude didn't call AskUserQuestion when the check asked it to.")))

    def test_a_turn_its_stop_hook_doesnt_end_fails_at_chat(self):
        self.mode(no_hooks=["Stop"])
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat ran no Stop hook for its first turn within 3 seconds.")))

    def test_a_turn_whose_end_claude_code_doesnt_record_fails_at_chat(self):   # re-review, out-of-scope 1
        # Relay knows a turn finished, though its Stop hook never reached it, by what Claude Code records as it ends:
        # stop_hook_summary, then turn_duration. A release that stops writing them would have Relay carry on a turn
        # that had finished.
        for written, missing in (([], "stop_hook_summary or turn_duration"), (["stop_hook_summary"], "turn_duration"),
                                 (["turn_duration"], "stop_hook_summary")):
            with self.subTest(written=written):
                self.mode(turn_ends=written)
                self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
                    f"The chat's transcript didn't record its first turn ending within 3 seconds: no {missing} after "
                    "its reply.")))

    def test_a_chat_stopped_as_relay_stops_one_must_say_other(self):
        # A restart of the mini, or Relay's own stop, tells a chat to end: SessionEnd's reason "other" is how Relay
        # tells that from Charles ending his chat, so that a restart brings the chat back.
        self.mode(end_on_term="prompt_input_exit")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Relay stopped the chat, and its SessionEnd hook gave the reason prompt_input_exit, not other.")))
        self.mode(end_on_term=None)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Relay stopped the chat, and it ran no SessionEnd hook within 3 seconds.")))

    def test_a_release_that_refuses_the_effort_relay_starts_its_chats_with_fails_at_chat(self):
        self.mode(refuse_flag="--effort")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat stopped before it showed Claude's prompt box. Its screen ended: error: unknown option "
            "'--effort'")))

    def test_the_move_goes_only_to_a_plan_a_move_would_take(self):
        check = ReleaseCheck(self.cfg, self.tmux, self.plans)
        self.second_plan()
        self.assertEqual(check._other_plan("a")["id"], "b")
        self.plans.cool("b")  # a move to it failed a minute ago: a move by hand still takes it
        self.assertEqual(check._other_plan("a")["id"], "b")
        limited = host_fakes.full_until(time.time() + 3600)
        for case, auth, usage in (("signed out", {"loggedIn": False}, None),
                                  ("expired", {"loginExpiresAt": "2026-01-01T00:00:00.000Z"}, None),
                                  ("limited", {}, limited)):
            with self.subTest(case):
                host_fakes.sign_in(self.cfg, "b", **auth)
                self.db.upsert("plans", {"id": "b", "usage": usage, "cooldown_until": None})
                self.refresh("b")
                self.assertEqual(self.plans.get("b")["auth"]["loggedIn"], case != "signed out")
                self.assertIsNone(check._other_plan("a"))

    def test_the_first_chat_has_ended_before_the_move_resumes_it(self):
        # One conversation never has two programs (the spec's anti-goal): when the move's window opens, no other
        # claude on the mini has the chat open.
        self.second_plan()
        sessions, opened, held = Sessions(self.db, self.cfg, self.tmux, self.plans), ReleaseCheck._open, []

        def watched(check, run, window, plan, args):
            if window == "check-move":
                held.append(sessions.holder(run.chat))
            return opened(check, run, window, plan, args)
        with mock.patch.object(ReleaseCheck, "_open", watched):
            self.assertTrue(self.run_check().passed)
        self.assertEqual(held, [None])

    def test_the_moved_chat_answers_its_plans_first_enable_question(self):
        # Plan b has never had a server of Relay's: its first Remote Control chat asks, as the server does.
        self.second_plan()
        self.mode(chat_asks_enable=True)
        self.assertEqual(self.run_check(), CheckResult(True, None, "The server, chat, move and usage steps passed."))
        self.assertTrue((self.cfg.plan_dir("b") / "rc-enabled").exists())

    def test_a_chat_that_asks_to_enable_remote_control_again_fails_at_chat(self):
        # The step before enabled the account. A release whose chats ask all the same would hold every chat of Relay's.
        self.mode(chat_asks_enable="always")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat didn't show Claude's prompt box within 3 seconds. Its screen ended: Enable Remote Control? "
            "(y/n)")))
        self.assertEqual(host_fakes.calls(self.cfg, "enable-answered"), [])

    def test_the_enable_answer_is_never_typed_above_a_live_box(self):
        self.second_plan()
        self.mode(say="Enable Remote Control? (y/n)\r\n")  # a reply quoting it, above the box
        self.assertTrue(self.run_check().passed)
        self.assertEqual([c["text"] for c in host_fakes.calls(self.cfg, "prompt")][1:], [STOP, RUN, ASK, RECALL])

    def test_a_notice_claude_code_closes_itself_is_closed_with_escape_and_the_check_passes(self):
        # Claude Code 2.1.334 starts with one in the prompt box's place for about 60 seconds, longer than a step.
        self.second_plan()
        self.mode(closing_notice=True)
        with self.assertLogs("relay.host", "INFO") as logged:
            self.assertTrue(self.run_check().passed)
        self.assertGreaterEqual(len(host_fakes.calls(self.cfg, "notice-escape")), 3)  # each program that showed it
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])  # which would pick "Apply (all models)"
        self.assertEqual(host_fakes.calls(self.cfg, "notice-input"), [])  # nor was a prompt typed into it
        said = [line for line in logged.output if "closes itself" in line]
        self.assertTrue(said, logged.output)
        self.assertNotIn("Autocompact", "".join(logged.output))  # the notice's words aren't logged

    def test_the_claude_in_chrome_question_is_answered_escape_in_every_window_and_the_check_passes(self):
        # A new account is asked as each claude starts, the chat started in Manual included.
        self.second_plan()
        self.mode(chrome_dialog=True)
        with self.assertLogs("relay.host", "INFO") as logged:
            self.assertTrue(self.run_check().passed)
        windows = [line for line in logged.output if "Claude in Chrome" in line]
        self.assertTrue(any("check-manual" in line for line in windows), logged.output)
        self.assertGreaterEqual(len(host_fakes.calls(self.cfg, "chrome-escape")), 3)  # the chats' and the idle claude's
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_an_escape_a_dialog_wasnt_taking_yet_is_pressed_again_and_the_check_passes(self):
        self.second_plan()
        for shown in ({"chrome_dialog": True}, {"closing_notice": True}):
            with self.subTest(shown=shown):
                self.mode(early_escape_lost=True, **shown)
                self.assertTrue(self.run_check().passed)
                self.assertGreaterEqual(len(host_fakes.calls(self.cfg, "escape-lost")), 1)
                self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_a_notice_that_stays_is_closed_no_faster_than_every_few_seconds_and_fails_the_step(self):
        self.mode(closing_notice="stays")
        started = time.monotonic()
        result = self.run_check(timeout=SHORT)
        self.assertEqual((result.passed, result.step), (False, "chat"))
        self.assertLess(time.monotonic() - started, 2 * SHORT + 6)
        self.assertLessEqual(len(host_fakes.calls(self.cfg, "notice-escape")), 2)  # at 0 and 3 seconds at most
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_a_step_ends_within_its_limit_whatever_its_settle(self):
        self.mode(no_statusline=True)
        started = time.monotonic()
        result = self.run_check(timeout=SHORT, settle=15.0)
        self.assertEqual((result.passed, result.step), (False, "chat"))
        self.assertLess(time.monotonic() - started, 2 * SHORT + 6)  # the server's step, the chat's, and their stops

    def test_the_moved_chat_cant_learn_the_code_word_from_memory(self):
        # What Claude's memory might have kept of the word during the chat step, in the check folder's project.
        self.second_plan()
        memory = self.cfg.plan_dir("a") / "projects" / "fake-project" / "memory"
        memory.mkdir(parents=True)
        (memory / "MEMORY.md").write_text("- code word: 3f9a1b2c\n")
        opened, there = ReleaseCheck._open, []

        def watched(check, run, window, plan, args):
            if window == "check-move":
                there.append(memory.exists())
            return opened(check, run, window, plan, args)
        with mock.patch.object(ReleaseCheck, "_open", watched):
            self.assertTrue(self.run_check().passed)
        self.assertEqual(there, [False])

    def test_the_code_word_is_in_no_file_under_the_folder_the_checks_chats_run_in(self):   # re-review, Minor 1
        # A chat resumed with nothing of its history, in bypass, could search the folder it runs in for the word and
        # pass the move step. Its hooks spool what it was asked, the word among it, so they spool elsewhere.
        self.second_plan()
        opened, found = ReleaseCheck._open, []

        def watched(check, run, window, plan, args):
            if window == "check-move":  # the moment a chat that forgot could look
                found.extend(str(path) for path in self.cfg.check_root.rglob("*")
                             if path.is_file() and run.word in path.read_text(errors="replace"))
                spooled = check.records.rglob("*.jsonl") if check.records.exists() else []
                self.assertTrue(any(run.word in path.read_text() for path in spooled))  # what its hooks reported
            return opened(check, run, window, plan, args)
        with mock.patch.object(ReleaseCheck, "_open", watched):
            self.assertTrue(self.run_check().passed)
        self.assertEqual(found, [])

    def test_the_second_prompt_waits_for_the_box_to_settle(self):
        # Claude's input takes a moment after a turn ends, as Relay's own delivery allows (contract C1).
        self.mode(deaf_after_turn=0.2)
        self.assertEqual(self.run_check(timeout=SHORT, settle=0.3),
                         CheckResult(True, None, "The server, chat and usage steps passed. The move wasn't tried: no "
                                                 "other plan is signed in with room."))
        self.assertEqual(host_fakes.calls(self.cfg, "input-lost"), [])

    def test_relay_failing_partway_is_no_verdict_on_the_release(self):
        # tmux or the disk failing says nothing of the release: no step is named, so it's tried again later.
        opened = self.tmux.open

        def failing(name, argv, cwd):
            if name == "check-chat":
                raise TmuxError("tmux new-window failed (exit 1): no space left on device")
            return opened(name, argv, cwd)
        with mock.patch.object(self.tmux, "open", side_effect=failing), self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.run_check(), CheckResult(False, None, (
                "Relay couldn't run the check, as its tmux server didn't answer.")))
        self.assertTrue(any("no space left on device" in line for line in logged.output), logged.output)
        self.assertEqual(self.check_windows(), [])

    def test_a_plan_that_isnt_there_is_no_verdict_on_the_release(self):
        check = ReleaseCheck(self.cfg, self.tmux, self.plans, timeout=SHORT)
        self.assertEqual(check.run(self.release, "nope"),
                         CheckResult(False, None, "Relay couldn't run the check: There's no plan nope."))

    def test_relays_database_failing_is_no_verdict_on_the_release(self):
        with mock.patch.object(self.plans, "rows", side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.run_check(), CheckResult(False, None, (
                "Relay couldn't run the check, as its database was busy or couldn't be read.")))
        self.assertTrue(any("database is locked" in line for line in logged.output), logged.output)
        self.assertEqual(self.check_windows(), [])

    def test_an_unexpected_error_is_no_verdict_on_the_release(self):
        with mock.patch.object(ReleaseCheck, "_server", side_effect=RuntimeError("boom")), \
                self.assertLogs("relay.host", "ERROR"):
            self.assertEqual(self.run_check(), CheckResult(False, None, (
                "Relay couldn't run the check. Relay Host's log says why.")))
        self.assertEqual(self.check_windows(), [])

    def test_a_status_line_that_cant_be_read_is_no_verdict_on_the_release(self):
        read = Path.read_text

        def failing(path, *args, **kwargs):
            if path.parent.name == "spool" and path.suffix == ".jsonl":  # the chat's status line, spooled
                raise PermissionError(13, "Permission denied", str(path))
            return read(path, *args, **kwargs)
        with mock.patch.object(Path, "read_text", failing):
            result = self.run_check(timeout=SHORT)
        self.assertEqual(result, CheckResult(False, None, (
            "Relay couldn't run the check, as it couldn't read or write a file of its own.")))

    def test_a_transcript_that_cant_be_read_is_no_verdict_on_the_release(self):
        opened = open

        def failing(path, *args, **kwargs):
            if str(path).endswith(".jsonl") and "/projects/" in str(path):
                raise PermissionError(13, "Permission denied", str(path))
            return opened(path, *args, **kwargs)
        with mock.patch("Host.transcripts.open", failing, create=True):
            result = self.run_check(timeout=SHORT)
        self.assertEqual(result, CheckResult(False, None, (
            "Relay couldn't run the check, as it couldn't read or write a file of its own.")))

    def test_each_fault_of_relays_own_is_said_plainly_and_logged_as_it_was(self):
        # The panel shows the detail as it is.
        for error, why in ((processes.Unlisted("ps -axo exited 1: sysctl: Operation timed out"),
                            "it couldn't list the mini's programs"),
                           (subprocess.TimeoutExpired(["tmux", "capture-pane"], 15), "a program it ran didn't finish"),
                           (release_check._Unstoppable("what ran in check-chat wouldn't stop"),
                            "a program it started wouldn't stop")):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(ReleaseCheck, "_server", side_effect=error), \
                    self.assertLogs("relay.host", "INFO") as logged:
                self.assertEqual(self.run_check(), CheckResult(False, None, f"Relay couldn't run the check, as {why}."))
            self.assertTrue(any(str(error) in line for line in logged.output), logged.output)

    def test_clear_never_raises(self):
        check = ReleaseCheck(self.cfg, self.tmux, self.plans)
        check.folder.parent.mkdir(parents=True, exist_ok=True)
        check.folder.write_text("")  # a file where its folder goes: nothing can be cleared
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertFalse(check.clear())
        self.assertIn("release check: couldn't clear", logged.output[0])

    def test_clear_ends_what_a_check_that_died_left_unless_a_check_runs(self):
        check = ReleaseCheck(self.cfg, self.tmux, self.plans)
        # What a check a restart cut short leaves: its chat still running in its window, and its transcript.
        check.folder.mkdir(parents=True)
        chat = str(uuid.uuid4())
        (check.folder / "chats").write_text(chat + "\n")
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{chat}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.tmux.open("check-chat", ["/bin/sleep", "600"], self.cfg.check_root)
        left = self.tmux.pane_pid("check-chat")
        lock = os.open(str(check.folder / "lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)  # a check runs: what's there is its own
        try:
            self.assertFalse(check.clear())
        finally:
            os.close(lock)
        self.assertEqual((self.check_windows(), transcript.exists()), (["check-chat"], True))
        self.assertTrue(check.clear())
        self.assertEqual((self.check_windows(), transcript.exists(), gone(left)), ([], False, True))

    def test_the_code_word_doesnt_stay_in_the_check_projects_memory(self):
        # What auto-memory would keep of the word, in the check folder's project, and another project's own memory.
        projects = self.cfg.plan_dir("a") / "projects"
        for project in ("fake-project", "-Users-charles-Developer-gleam"):
            (projects / project / "memory").mkdir(parents=True)
            (projects / project / "memory" / "MEMORY.md").write_text("- code word: 3f9a1b2c\n")
        self.assertTrue(self.run_check().passed)
        self.assertFalse((projects / "fake-project" / "memory").exists())
        self.assertTrue((projects / "-Users-charles-Developer-gleam" / "memory" / "MEMORY.md").exists())

    def test_a_chat_that_exits_at_once_is_said_to_have_stopped(self):
        self.mode(session_exits="error: unknown option '--name'")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat stopped before it showed Claude's prompt box. Its screen ended: error: unknown option "
            "'--name'")))

    def test_the_check_leaves_no_windows_behind(self):
        # A window a check that died left, its program still running.
        self.cfg.check_root.mkdir(parents=True, exist_ok=True)
        self.tmux.open("check-chat", ["/bin/sleep", "600"], self.cfg.check_root)
        left = self.tmux.pane_pid("check-chat")
        self.second_plan()
        self.assertTrue(self.run_check().passed)
        self.mode(no_statusline=True)
        self.assertEqual(self.run_check(timeout=SHORT).step, "chat")  # and one that fails partway
        self.assertEqual(self.check_windows(), [])
        started = [c["pid"] for c in host_fakes.calls(self.cfg) if c["kind"] in ("rc-start", "session", "idle")]
        self.assertEqual(len(started), 7)  # the chat in Manual among them
        self.assertEqual([pid for pid in started + [left] if not gone(pid)], [])
        self.assertEqual(self.transcripts(), [])

    # What Relay reads of Claude Code 2.1.330, which a release could change

    def test_nothing_is_typed_into_a_chat_whose_prompt_box_never_shows(self):
        self.mode(no_prompt_box=True)
        result = self.run_check(timeout=SHORT)
        self.assertEqual((result.passed, result.step), (False, "chat"))
        self.assertTrue(result.detail.startswith("The chat didn't show Claude's prompt box within 3 seconds."))
        self.assertEqual(host_fakes.calls(self.cfg, "prompt"), [])

    def test_a_chat_counts_as_remote_only_once_its_transcript_says_it_is_active(self):
        self.mode(rc_said="Remote Control failed to connect")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "The chat didn't record Remote Control as active within 3 seconds. Claude Code recorded: Remote Control "
            "failed to connect")))
        self.assertEqual(host_fakes.calls(self.cfg, "prompt"), [])

    def test_a_stop_mark_in_another_form_fails_at_chat(self):
        self.mode(stop_mark="[Turn stopped]")
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Escape didn't leave Claude Code's stop mark in the transcript within 3 seconds.")))
        self.assertEqual(len(host_fakes.calls(self.cfg, "escape")), 1)  # once, after its reply began

    def test_a_turn_is_stopped_only_while_the_footer_says_it_runs(self):   # review I5: what Relay reads windows by
        self.mode(quiet_footer=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "chat", (
            "Claude's footer didn't say the chat's second turn was under way, so it wasn't stopped.")))
        self.assertEqual(host_fakes.calls(self.cfg, "escape"), [])

    def test_a_resumed_chat_needs_its_own_remote_control_record(self):
        # The transcript it resumes already records Remote Control as active, from the chat before the move.
        self.second_plan()
        self.mode(rc_inactive_on_resume=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "move", (
            "The chat resumed under B didn't record Remote Control as active within 3 seconds.")))

    # The spec's steps

    def test_a_chat_that_forgets_what_it_was_told_fails_at_move(self):
        self.second_plan()
        projects = self.cfg.plan_dir("b") / "projects"
        projects.unlink()
        projects.mkdir()  # plan b keeps conversations of its own, so the resumed chat has nothing to go on
        result = self.run_check(timeout=SHORT)
        self.assertEqual((result.passed, result.step), (False, "move"))
        self.assertTrue(result.detail.startswith("The chat resumed under B didn't remember this conversation's code "
                                                 "word."))
        self.assertEqual(glob.glob(str(projects / "*" / "*.jsonl")), [])  # its transcript there goes too

    def test_a_usage_panel_that_cant_refresh_fails_at_usage(self):
        self.mode(usage_stale=True)
        self.assertEqual(self.run_check(timeout=SHORT), CheckResult(False, "usage", (
            "/usage didn't show fresh numbers for the plan within 3 seconds.")))


if __name__ == "__main__":
    unittest.main()
