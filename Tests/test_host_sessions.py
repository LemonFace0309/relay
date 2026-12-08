from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.claude import ENV_KEEP  # noqa: E402
from Contracts.tmux_session import TmuxError  # noqa: E402
from Host import HostError, processes, transcripts  # noqa: E402
from Host.db import HostDB, set_state  # noqa: E402
from Host.screen import chrome_asking, closing_notice, prompt_up  # noqa: E402
from Host.folders import Folders  # noqa: E402
from Host.ingest import CONTINUE_BACKGROUND, Ingest  # noqa: E402
from Host.locks import exclusive  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.sessions import (CONTINUE, DIALOG_HOLD, NOTICE_WINDOW, ENDED_WAIT, FIRST_THINK, HELD,  # noqa: E402
                           LIMIT_GRACE, RC_WAIT, REVIVE_AGAIN_SECONDS, UNCHECKED, UNLISTED, WAITING_SECONDS, Sessions,
                           continue_id, limit_continue_id, turn_stopped, chat_name)
from Host.tmux import HostTmux  # noqa: E402
from Host.transcripts import (_records, api_error, asked_since, background_work, ended_in_apps,  # noqa: E402
                              limit_resets, limit_stop, reply_began, transcript_has, turn_finished,
                              waits_for_charles)
from Host.transfer import Transfer  # noqa: E402

# What a session's environment may hold: Contracts.claude's short list and the four Relay sets. The rest are added
# by the fake itself, not Relay: macOS adds __CF_USER_TEXT_ENCODING, /usr/bin/python3 (Xcode's shim) adds the
# developer variables, and Python's locale coercion sets LC_CTYPE.
ALLOWED_ENV = set(ENV_KEEP) | {"TERM", "DISABLE_AUTOUPDATER", "CLAUDE_CONFIG_DIR", "RELAY_SESSION",
                               "__CF_USER_TEXT_ENCODING", "SDKROOT", "CPATH", "LIBRARY_PATH", "MANPATH", "LC_CTYPE"}
# More than the end of a transcript Relay reads for everything but background work (Host.transcripts._tail).
PAST_TAIL = transcripts.TRANSCRIPT_TAIL + 64 * 1024


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = Path(folder) / "chat.jsonl"

    def write(self, *lines):
        with open(self.path, "a") as stream:
            for line in lines:
                stream.write((line if isinstance(line, str) else json.dumps(line)) + "\n")

    @staticmethod
    def user(content, **extra):
        return dict({"type": "user", "message": {"role": "user", "content": content}}, **extra)

    def test_a_transcripts_records_are_its_lines_that_read_as_objects(self):
        self.assertEqual(list(_records(None)), [])
        self.assertEqual(list(_records(str(self.path))), [])  # no transcript yet
        asked, ended = self.user("Fix the login screen"), {"type": "system", "subtype": "turn_duration"}
        bare = {"type": "user", "message": "not an object"}
        self.write(asked, "not JSON", "[1, 2]", ended, bare, '{"type": "assistant", "mess')
        self.assertEqual(list(_records(str(self.path))), [asked])
        self.assertEqual(list(_records(str(self.path), need_message=False)), [asked, ended, bare])
        self.assertEqual(list(_records(str(self.path), reverse=True, need_message=False)), [bare, ended, asked])
        # A transcript that can't be read reads as nothing written, unless strict.
        unreadable = self.path.parent / "unreadable.jsonl"
        unreadable.mkdir()
        self.assertEqual(list(_records(str(unreadable))), [])
        with self.assertRaises(OSError):
            list(_records(str(unreadable), strict=True))

    def test_a_chat_ended_in_claudes_apps_says_so_until_its_remote_control_connects_again(self):   # G3
        def system(subtype, content, at):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".000Z"
            return {"type": "system", "subtype": subtype, "content": content, "isMeta": False, "timestamp": stamp}
        path, now = str(self.path), time.time()
        active = lambda at: system("bridge_status", "/remote-control is active · Continue here", at)
        ended = lambda at: system("informational", host_fakes.DISCONNECTED, at)
        self.write(active(now - 60))
        self.assertFalse(ended_in_apps(path))
        self.write(self.user("Remote Control disconnected (code 4090), it says: why?"))  # asked about, not recorded
        self.assertFalse(ended_in_apps(path))
        self.write(ended(now - 30))
        self.assertTrue(ended_in_apps(path))
        self.assertTrue(ended_in_apps(path, since=now - 40))
        self.assertFalse(ended_in_apps(path, since=now - 20))  # before the program that runs now started
        self.write(active(now - 10))  # resumed: its Remote Control connects again
        self.assertFalse(ended_in_apps(path))
        # Only what Charles did in Claude's apps: ended, archived or deleted it there, or opened it on another device.
        # Not the session moving region, nor a failure of the connection, which Claude Code offers to reconnect.
        for said, ends in ((host_fakes.DELETED, True), (host_fakes.TAKEN_OVER, True), (host_fakes.MOVED_REGION, False),
                           (host_fakes.WENT_STALE, False), (host_fakes.NOT_ACTIVE_WORKER, False)):
            with self.subTest(said=said):
                self.path.unlink()
                self.write(active(now - 60), system("informational", said, now - 30))
                self.assertEqual(ended_in_apps(path), ends)

    def test_background_work_runs_until_claude_code_says_it_finished(self):   # G5
        path, now = str(self.path), time.time()
        self.write(self.user("Start the dev server and check the build"))
        host_fakes.run_in_background(self.path, "bdtaoz5og", at=now - 30)  # a shell run in the background
        host_fakes.run_in_background(self.path, "a71a32e2b6", at=now - 20, agent=True)  # an agent
        self.write(self.user([{"type": "tool_result", "tool_use_id": "toolu_late", "is_error": False,
                               "content": "Command did not complete within its 20s timeout and was moved to the "
                                          "background (ID: b2vee2dby). Output is being written to: …"}],
                             timestamp=time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 10)),
                             toolUseResult={"stdout": "", "stderr": "", "interrupted": False,
                                            "backgroundTaskId": "b2vee2dby", "timedOutAfterMs": 20000}))
        self.assertEqual(background_work(path), ["bdtaoz5og", "a71a32e2b6", "b2vee2dby"])
        self.assertEqual(background_work(path, since=now - 25), ["a71a32e2b6", "b2vee2dby"])  # what this program ran
        host_fakes.background_done(self.path, "bdtaoz5og")
        host_fakes.background_done(self.path, "a71a32e2b6", how="attached")
        self.assertEqual(background_work(path), ["b2vee2dby"])
        host_fakes.background_done(self.path, "b2vee2dby", status="stopped", how="turn")  # its program had ended
        self.assertEqual(background_work(path), [])

    def test_background_work_claude_stopped_with_taskstop_has_ended(self):   # 2026-12-03
        # Claude Code 2.1.335 sends no notification for a task TaskStop stops: its result is all that says so. The
        # mini's "New Videos Prep Nov 30" held every restart for a shell stopped that way the day before.
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "bbezefxgv", at=now - 60)
        host_fakes.run_in_background(self.path, "a725c54ce9a3e499a", at=now - 50, agent=True)
        self.write(self.user([{"type": "tool_result", "tool_use_id": "toolu_read", "is_error": False,
                               "content": "Successfully stopped task: a725c54ce9a3e499a (a test's words)"}],
                             toolUseResult={"type": "text", "file": {"filePath": "/Users/someone/notes.md"}}))
        self.assertEqual(background_work(path), ["bbezefxgv", "a725c54ce9a3e499a"])  # words read in a file: no stop
        stopped = "Successfully stopped task: bbezefxgv (cd ~/Developer/content-calendar && python3 scripts/cal.py add)"
        self.write(self.user([{"type": "tool_result", "tool_use_id": "toolu_stop", "is_error": False,
                               "content": json.dumps({"message": stopped})}],
                             toolUseResult={"message": stopped, "task_id": "bbezefxgv", "task_type": "local_bash",
                                            "command": "cd ~/Developer/content-calendar"}))
        self.assertEqual(background_work(path), ["a725c54ce9a3e499a"])
        said = "Successfully stopped task: a725c54ce9a3e499a (Edit nested corners reel)"
        self.write(self.user([{"type": "tool_result", "tool_use_id": "toolu_stop2", "content": said}],
                             toolUseResult={"message": said, "task_id": "a725c54ce9a3e499a",
                                            "task_type": "local_agent", "command": "Edit nested corners reel"}))
        self.assertEqual(background_work(path), [])

    def test_background_work_is_only_what_claude_code_says_it_started(self):   # G fix round, review I4
        # A file Claude read, a search or a diff can hold the very words of a background task's result, Relay's own
        # code and notes among them: only Claude Code's own record of the call's result says it started one.
        self.write(self.user("What does background_work look for?"))
        self.write(self.user([{"type": "tool_result", "tool_use_id": "toolu_read", "is_error": False,
                               "content": "   1\t# The background task a call's result names: \"Command running in "
                                          "background with ID: bdtaoz5og.\" or \"… moved to the background (ID: "
                                          "b2vee2dby).\""}],
                             toolUseResult={"type": "text", "file": {"filePath": "/Users/someone/Host/transcripts.py"}}))
        self.assertEqual(background_work(str(self.path)), [])

    def test_background_work_is_a_shell_or_an_agent_read_a_record_at_a_time(self):   # watch: subagents
        # What the watch shows of it: Claude Code's record of each piece, read one line at a time (background_said),
        # and what's still running, folded as background_work folds them (background_running), with its kind.
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "bdtaoz5og", at=now - 30)
        host_fakes.run_in_background(self.path, "a71a32e2b6", at=now - 20, agent=True)
        host_fakes.run_in_background(self.path, "a9c4e1f00d", at=now - 10, agent=True)
        host_fakes.background_done(self.path, "a71a32e2b6", how="attached")
        said = [transcripts.background_said(line) for line in _records(path, need_message=False)]
        self.assertEqual([start[:2] for _, start, _ in said if start],
                         [("bdtaoz5og", "shell"), ("a71a32e2b6", "agent"), ("a9c4e1f00d", "agent")])
        self.assertAlmostEqual([start for _, start, _ in said if start][0][2], now - 30, delta=0.01)  # Claude's time
        self.assertEqual([[task for task, _ in finished] for finished, _, _ in said if finished], [["a71a32e2b6"]])
        self.assertEqual(transcripts.background_running(said), [("bdtaoz5og", "shell"), ("a9c4e1f00d", "agent")])
        self.assertEqual(transcripts.background_running(said, since=now - 15), [("a9c4e1f00d", "agent")])
        self.assertEqual(background_work(path), ["bdtaoz5og", "a9c4e1f00d"])  # the same work, by its IDs

    def test_an_agent_that_stopped_with_work_of_its_own_running_still_runs(self):   # 2026-12-09
        # A move cut a chat's round of work without a word of it: the notification that its agent was waiting on its
        # own background work says "completed", and Relay read the agent as finished.
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "a71a32e2b6", at=now - 60, agent=True)
        host_fakes.agent_waiting(self.path, "a71a32e2b6", at=now - 30)
        self.assertEqual(background_work(path), ["a71a32e2b6"])
        host_fakes.background_done(self.path, "a71a32e2b6")
        self.assertEqual(background_work(path), [])

    def test_an_agent_left_waiting_half_a_day_has_ended(self):   # 2026-12-09
        # Some never say more: an agent whose work was done while a wait of its own still ran. Every one that did
        # report an end did so within 9 hours of saying it was waiting.
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "a-long", at=now - 13 * 3600, agent=True)
        host_fakes.run_in_background(self.path, "a-lately", at=now - 13 * 3600, agent=True)
        host_fakes.agent_waiting(self.path, "a-long", at=now - 12.5 * 3600)
        host_fakes.agent_waiting(self.path, "a-lately", at=now - 11 * 3600)
        self.assertEqual(background_work(path), ["a-lately"])
        # And one read while it still counted stops counting once the time is up, though nothing more is written.
        with mock.patch.object(transcripts.time, "time", return_value=now + 2 * 3600):
            self.assertEqual(background_work(path), [])

    def test_a_finished_agent_sent_more_to_do_runs_again(self):   # 2026-12-09
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "a71a32e2b6", at=now - 300, agent=True)
        host_fakes.background_done(self.path, "a71a32e2b6")
        host_fakes.resume_agent(self.path, "a71a32e2b6", at=now - 20)
        self.assertEqual(background_work(path), ["a71a32e2b6"])
        # The program that resumed it runs it, even when an earlier program started it first.
        self.assertEqual(background_work(path, since=now - 100), ["a71a32e2b6"])
        self.assertEqual(background_work(path, since=now - 10), [])
        host_fakes.background_done(self.path, "a71a32e2b6", result="Checked the build again.")
        self.assertEqual(background_work(path), [])

    def test_a_notice_written_again_doesnt_end_a_resumed_agent(self):   # 2026-12-09 review
        # Claude Code writes a queued notice again as Claude takes it up, which can come after Claude has already sent
        # that agent more to do: so for 3 of 378 resumes on the mini.
        path = str(self.path)
        host_fakes.run_in_background(self.path, "a71a32e2b6", agent=True)
        host_fakes.background_done(self.path, "a71a32e2b6")  # queued while Claude's turn ran
        host_fakes.resume_agent(self.path, "a71a32e2b6")
        host_fakes.background_done(self.path, "a71a32e2b6", how="attached")  # the same notice, taken up
        self.assertEqual(background_work(path), ["a71a32e2b6"])
        host_fakes.background_done(self.path, "a71a32e2b6", result="Checked the build again.")
        self.assertEqual(background_work(path), [])

    def test_a_monitor_watches_until_it_ends_or_its_time_is_up(self):   # 2026-12-09
        path, now = str(self.path), time.time()
        host_fakes.start_monitor(self.path, "bwatching1", at=now - 30, seconds=600)
        host_fakes.start_monitor(self.path, "btimedout1", at=now - 900, seconds=600)  # no word of it since
        host_fakes.start_monitor(self.path, "bforever01", at=now - 90000, seconds=600, persistent=True)
        self.assertEqual(background_work(path), ["bwatching1", "bforever01"])
        running = transcripts.Background(path).read()
        self.assertEqual(running, [("bwatching1", "shell"), ("bforever01", "shell")])  # as a shell, for the watch
        host_fakes.background_done(self.path, "bwatching1")
        self.assertEqual(background_work(path), ["bforever01"])

    def test_a_line_reads_as_the_object_it_holds_from_text_or_bytes(self):   # watch: subagents
        self.assertEqual(transcripts.record('{"type": "user"}'), {"type": "user"})
        # Bytes as _tail reads them: UTF-8, and a byte that isn't, as U+FFFD; U+2028 inside a record is no line end.
        self.assertEqual(transcripts.record(b'{"text": "caf\xc3\xa9 \xff \xe2\x80\xa8"}'), {"text": "café �  "})
        for line in ("", "not JSON", "[1, 2]", '{"type": "user", "mess', b'{"type": "assi'):
            self.assertIsNone(transcripts.record(line), line)

    def test_a_line_nested_too_deep_to_read_is_no_record(self):   # restart-background, watch review Minor 1
        # Python's JSON reader gives up on one with RecursionError, not ValueError: every reader of the transcript
        # skips it, as any line that doesn't read, rather than stopping at it.
        deep = '{"isAsync": true, "x": ' + "[" * 100000 + "]" * 100000 + "}"
        self.assertIsNone(transcripts.record(deep))
        self.assertIsNone(transcripts.record(deep.encode()))
        self.write(deep)
        host_fakes.run_in_background(self.path, "a71a32e2b6", agent=True)
        self.assertEqual(background_work(str(self.path)), ["a71a32e2b6"])
        self.assertFalse(turn_finished(str(self.path)))

    def test_background_work_counts_work_started_before_the_transcripts_last_4_mb(self):   # restart-background
        # The reel chat's transcript ran to 14 MB, and a restart counted only the work named in its last 4 MB: 9 of
        # its 20 agents. Everything its program started counts, wherever it is in the transcript.
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "a71a32e2b6", at=now - 50, agent=True)
        host_fakes.ordinary_turns(self.path, PAST_TAIL)
        host_fakes.run_in_background(self.path, "bdtaoz5og", at=now - 10)
        self.assertEqual(background_work(path, since=now - 60), ["a71a32e2b6", "bdtaoz5og"])
        self.assertEqual(background_work(path), ["a71a32e2b6", "bdtaoz5og"])

    def test_work_started_before_the_last_4_mb_runs_until_a_notification_says_it_ended(self):   # restart-background
        path, now = str(self.path), time.time()
        host_fakes.run_in_background(self.path, "a71a32e2b6", at=now - 50, agent=True)
        host_fakes.run_in_background(self.path, "a9c4e1f00d", at=now - 40, agent=True)
        host_fakes.ordinary_turns(self.path, PAST_TAIL)
        self.assertEqual(background_work(path, since=now - 60), ["a71a32e2b6", "a9c4e1f00d"])
        host_fakes.background_done(self.path, "a71a32e2b6", how="attached")
        self.assertEqual(background_work(path, since=now - 60), ["a9c4e1f00d"])
        host_fakes.ordinary_turns(self.path, PAST_TAIL)  # and stays finished, however much is written after
        self.assertEqual(background_work(path, since=now - 60), ["a9c4e1f00d"])

    def test_work_started_before_its_program_never_counts_wherever_it_is_in_the_transcript(self):   # restart-background
        path, now = str(self.path), time.time()
        since = now - 60  # when the chat's program started
        host_fakes.run_in_background(self.path, "a-before", at=since - 120, agent=True)  # the program before's
        host_fakes.run_in_background(self.path, "a-this", at=since + 5, agent=True)
        host_fakes.ordinary_turns(self.path, PAST_TAIL)
        # Written later, but by Claude Code's time for it before the program: real transcripts hold such lines.
        host_fakes.run_in_background(self.path, "b-before", at=since - 30)
        host_fakes.run_in_background(self.path, "b-this", at=now)
        self.assertEqual(background_work(path, since), ["a-this", "b-this"])
        self.assertEqual(background_work(path), ["a-before", "a-this", "b-before", "b-this"])  # no start known: all

    def test_a_transcript_read_again_unchanged_is_parsed_once(self):   # /simplify D4
        path = str(self.path)
        self.write(self.user("Fix the login screen"), self.assistant({"type": "text", "text": "On it"}))
        with mock.patch.object(transcripts, "json", wraps=json) as parsing:
            self.assertTrue(reply_began(path))
            self.assertTrue(transcript_has(path, "Fix the login screen"))
            self.assertFalse(turn_finished(path))
            self.assertEqual(parsing.loads.call_count, 3)  # its two lines, and the nothing after the last newline
            # A change in size reads it afresh.
            self.write({"type": "system", "subtype": "turn_duration"})
            self.assertTrue(turn_finished(path))
            self.assertEqual(parsing.loads.call_count, 7)
            # So does one written over in place, at the same size.
            self.path.write_text(self.path.read_text().replace("login", "lgoin"))
            self.assertTrue(transcript_has(path, "Fix the lgoin screen"))
            self.assertFalse(transcript_has(path, "Fix the login screen"))

    def test_a_turn_is_stopped_when_its_last_mark_is_claude_codes(self):
        self.assertFalse(turn_stopped(None))
        self.assertFalse(turn_stopped(str(self.path)))  # no transcript yet
        self.write(self.user("Delete the old migrations"),
                   {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "On it"}]}})
        self.assertFalse(turn_stopped(str(self.path)))  # under way
        self.write(self.user([{"type": "text", "text": "[Request interrupted by user]"}]))
        self.assertTrue(turn_stopped(str(self.path)))
        # What Claude Code writes after the mark without a new turn leaves it stopped: its own notes, a command's
        # output, a cut line.
        self.write(self.user("<command-name>/model</command-name>"), self.user("Caveat: local commands", isMeta=True),
                   self.user("[This turn ended before it finished.]"), '{"type": "user", "mess')
        self.assertTrue(turn_stopped(str(self.path)))
        # Something asked after it starts a turn of its own: a prompt, a long paste, or photos alone.
        for asked in ("No, keep those", '\n\n<pasted_content id="1">\nkeep them\n</pasted_content id="1">\n',
                      [{"type": "image", "source": {"type": "base64", "data": "AAAA"}}]):
            with self.subTest(asked=asked):
                self.path.unlink()
                self.write(self.user("Delete them"), self.user([{"type": "text", "text": "[Request interrupted by user]"}]),
                           self.user(asked))
                self.assertFalse(turn_stopped(str(self.path)))
        # Stopped during a tool call: its result, then the mark for tool use.
        self.write(self.user([{"type": "tool_result", "tool_use_id": "t1", "content": "refused", "is_error": True}]),
                   self.user([{"type": "text", "text": "[Request interrupted by user for tool use]"}]))
        self.assertTrue(turn_stopped(str(self.path)))

    @staticmethod
    def assistant(*blocks):
        return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}

    def test_a_reply_has_begun_once_claude_code_records_a_block_after_the_last_prompt(self):   # Ruling 21
        self.assertFalse(reply_began(None))
        self.assertFalse(reply_began(str(self.path)))  # no transcript yet
        self.write(self.user("Fix the login screen"))
        self.assertFalse(reply_began(str(self.path)))  # still thinking, or stopped before Claude answered
        # What Claude Code records of its own after a prompt isn't an answer: its notes, a command's output, its
        # system records.
        self.write(self.user("Caveat: local commands", isMeta=True), self.user("<command-name>/model</command-name>"),
                   {"type": "system", "subtype": "bridge_status", "content": "/remote-control is active"})
        self.assertFalse(reply_began(str(self.path)))
        self.write(self.assistant({"type": "thinking", "thinking": "The form posts twice", "signature": "s"}))
        self.assertTrue(reply_began(str(self.path)))
        # A tool's result and a stop mark after the reply leave it begun: whether the turn was stopped is
        # turn_stopped's to say.
        self.write(self.assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}),
                   self.user([{"type": "tool_result", "tool_use_id": "t1", "content": "refused", "is_error": True}]),
                   self.user([{"type": "text", "text": "[Request interrupted by user for tool use]"}]),
                   {"type": "system", "subtype": "turn_duration"}, '{"type": "assistant", "mess')
        self.assertTrue(reply_began(str(self.path)))
        # Something asked after it starts a turn of its own, not yet answered.
        self.write(self.user("Now the signup screen"))
        self.assertFalse(reply_began(str(self.path)))

    # Claude Code's own records, in the shapes 4,495 of its transcripts hold.
    NO_RESPONSE = {"type": "assistant", "message": {"model": "<synthetic>", "content": [
        {"type": "text", "text": "No response requested."}]}}
    NOTIFICATION = "<task-notification>\n<task-id>b1</task-id>\n<summary>Done</summary>\n</task-notification>"
    REMINDER = "<system-reminder>\nThe user's todo list is empty.\n</system-reminder>"

    @staticmethod
    def api_error(kind, text):
        return {"type": "assistant", "isApiErrorMessage": True, "error": kind,
                "message": {"model": "<synthetic>", "content": [{"type": "text", "text": text}]}}

    @staticmethod
    def ended(subtype):
        """What Claude Code records as a turn ends: its stop_hook_summary, then its turn_duration."""
        return {"type": "system", "subtype": subtype, "isMeta": False}

    def test_a_turn_claude_code_recorded_as_over_is_finished(self):   # E2 (hunt 2B I1)
        reply = self.assistant({"type": "text", "text": "Renamed all 12 lesson files."})
        over = (self.ended("stop_hook_summary"), self.ended("turn_duration"))
        for lines, finished in (([], False),
                                ([reply], False),  # Claude is still at it, or its records never came
                                ([reply, *over], True),
                                ([reply, over[1]], True),
                                ([reply, *over, self.user(self.NOTIFICATION)], True),  # Claude Code's own, not asked
                                # A Stop hook that sent Claude on: what Claude writes after its summary carries on.
                                ([reply, over[0], self.assistant({"type": "text", "text": "Checking the tests"})],
                                 False),
                                ([reply, *over, self.user("Now the signup screen")], False),  # a turn of its own
                                # A turn an API error ended is the error's to say (Ruling 28).
                                ([self.api_error("rate_limit", "You've hit your 5-hour limit"), *over], False),
                                ([reply, self.NO_RESPONSE, *over], True)):
            with self.subTest(lines=lines):
                self.path.unlink(missing_ok=True)
                self.write(self.user("Rename the lesson files"), *lines)
                self.assertEqual(turn_finished(str(self.path)), finished)
        self.assertFalse(turn_finished(None))

    @staticmethod
    def calls(name, tool_id="toolu_1"):
        return TranscriptTests.assistant({"type": "tool_use", "id": tool_id, "name": name, "input": {}})

    def test_a_turn_that_waits_for_charles_says_so(self):   # E13, Ruling 36: a question or a plan, never a mode
        answer = self.user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": "Yes, drop it"}])
        # Claude Code records each call of a message as its own record, and runs the others while a question waits.
        ran = self.user([{"type": "tool_result", "tool_use_id": "toolu_2", "content": "a.db"}])
        for lines, waiting in (([], False),
                               ([self.calls("AskUserQuestion")], True),
                               ([self.calls("ExitPlanMode")], True),
                               ([self.calls("AskUserQuestion"), self.NO_RESPONSE], True),
                               ([self.calls("AskUserQuestion"), answer], False),  # answered
                               ([self.calls("AskUserQuestion"), self.calls("Bash", "toolu_2")], True),
                               ([self.calls("AskUserQuestion"), self.calls("Bash", "toolu_2"), ran], True),
                               ([self.calls("AskUserQuestion"), self.calls("Bash", "toolu_2"), ran, answer], False),
                               ([self.calls("Bash")], False),  # a tool runs: no answer needed
                               ([self.calls("AskUserQuestion"), self.user("Never mind")], False),
                               ([self.calls("EnterPlanMode"), self.assistant({"type": "text", "text": "Reading"})],
                                False),  # planning, which carries on whatever mode it's in
                               ([self.calls("EnterPlanMode"), self.calls("ExitPlanMode", "toolu_2")], True)):
            with self.subTest(lines=lines):
                self.path.unlink(missing_ok=True)
                self.write(self.user("Clean up the old databases"), *lines)
                self.assertEqual(waits_for_charles(str(self.path)), waiting)

    def test_no_response_requested_isnt_claude_answering(self):   # Ruling 21
        # Claude Code writes "No response requested." where a prompt got no answer, just before the next message:
        # one stopped before its first block, then a notification or a reminder, is still unanswered.
        for after in (self.user(self.NOTIFICATION), self.user(self.REMINDER), self.user(self.REMINDER, isMeta=True)):
            with self.subTest(after=after["message"]["content"][:20]):
                self.path.unlink(missing_ok=True)
                self.write(self.user("Fix the login screen"), self.NO_RESPONSE, after)
                self.assertFalse(reply_began(str(self.path)))
                self.assertFalse(turn_stopped(str(self.path)))
        # Read past it, a reply Claude had begun is still begun.
        self.path.unlink()
        self.write(self.user("Fix the login screen"),
                   self.assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}),
                   self.user([{"type": "tool_result", "tool_use_id": "t1", "content": "app.py"}]),
                   self.NO_RESPONSE, self.user(self.NOTIFICATION))
        self.assertTrue(reply_began(str(self.path)))

    def test_the_usage_limit_that_ended_a_turn_is_read_with_its_record(self):
        said = "You've hit your 5-hour limit · resets 9am (America/New_York)"
        stop = dict(self.api_error("rate_limit", said), uuid="5b0f2c1e-7d4a-4f0e-9c1a-2b3c4d5e6f70",
                    timestamp="2026-12-05T12:05:23.114Z")
        when = datetime(2026, 12, 5, 12, 5, 23, 114000, tzinfo=timezone.utc).timestamp()
        dropped = self.api_error("server_error", "API Error: Connection dropped (ECONNRESET)")
        for lines, found in (([stop], {"id": stop["uuid"], "time": when, "text": said}),
                             # Claude Code's notes and a background task's notification after it don't answer it.
                             ([stop, self.NO_RESPONSE, self.user(self.NOTIFICATION)],
                              {"id": stop["uuid"], "time": when, "text": said}),
                             ([dropped], None),  # another API error
                             ([stop, self.user("keep going")], None),  # asked again since
                             ([dict(stop, uuid=None)], {"id": stop["timestamp"], "time": when, "text": said}),
                             ([dict(stop, uuid=None, timestamp=None)], None), ([], None)):
            with self.subTest(lines=lines):
                self.path.unlink(missing_ok=True)
                self.write(self.user("Find more to clean up"), *lines)
                self.assertEqual(limit_stop(str(self.path)), found)

    def test_when_a_usage_limit_resets_is_read_from_what_claude_code_showed(self):
        # Wordings Claude Code 2.1.3xx wrote to Charles's transcripts: within a day, a time in the zone it names;
        # further out, a date too.
        new_york, toronto, shanghai = (ZoneInfo(name) for name in ("America/New_York", "America/Toronto",
                                                                   "Asia/Shanghai"))

        def at(*fields, zone=new_york):
            return datetime(*fields, tzinfo=zone).timestamp()
        stopped = at(2026, 12, 5, 7, 5, 23)
        for said, resets in (("You've hit your 5-hour limit · resets 9am (America/New_York)", at(2026, 12, 5, 9, 0)),
                             ("You've hit your 5-hour limit · resets 4:10am (Asia/Shanghai)",
                              at(2026, 12, 6, 4, 10, zone=shanghai)),  # 20:05 there, so the next day's
                             ("You've hit your session limit · resets 8:40pm (America/Toronto)",
                              at(2026, 12, 5, 20, 40, zone=toronto)),
                             ("You've hit your 5-hour limit · resets 2am (America/New_York)", at(2026, 12, 6, 2, 0)),
                             # The message drops the seconds: its own minute is today's.
                             ("You've hit your 5-hour limit · resets 7:05am (America/New_York)",
                              at(2026, 12, 5, 7, 5)),
                             ("You've hit your weekly limit · resets Dec 8 at 9am (America/New_York)",
                              at(2026, 12, 8, 9, 0)),
                             ("You've hit your weekly limit · resets Jan 2 at 6am (America/New_York)",
                              at(2027, 1, 2, 6, 0)),  # December's message for January
                             ("You've hit your weekly limit · resets Jan 2, 2027 at 6am (America/New_York)",
                              at(2027, 1, 2, 6, 0)),
                             ("You've hit your weekly limit · resets Dec 8, 9am (America/New_York)",
                              at(2026, 12, 8, 9, 0)),
                             ("You've hit your 5-hour limit · resets 9 AM (America/New_York)",
                              at(2026, 12, 5, 9, 0)),
                             # What it can't place: no reset, a zone or a time that doesn't exist, no zone.
                             ("You've hit your monthly spend limit · raise it at "
                              "claude.ai/settings/usage?from=cc_cli_limit_message", None),
                             ("You've hit your 5-hour limit · resets 9am (Mars/Olympus_Mons)", None),
                             ("You've hit your 5-hour limit · resets 13pm (America/New_York)", None),
                             ("You've hit your weekly limit · resets Feb 30 at 9am (America/New_York)", None),
                             ("You've hit your 5-hour limit · resets 9am", None), ("", None)):
            with self.subTest(said=said):
                self.assertEqual(limit_resets(said, stopped), resets)
        self.assertIsNone(limit_resets("You've hit your 5-hour limit · resets 9am (America/New_York)", None))
        # The next day's reset keeps its time of day across a change of the clocks.
        self.assertEqual(limit_resets("You've hit your 5-hour limit · resets 9am (America/New_York)",
                                      at(2027, 3, 13, 10, 0)), at(2027, 3, 14, 9, 0))

    def test_an_api_error_that_ended_a_turn_is_read_by_its_kind(self):   # Ruling 28
        self.assertIsNone(api_error(None))
        limit = self.api_error("rate_limit", "You've hit your weekly limit · resets Nov 6 at 5am")
        dropped = self.api_error("server_error", "API Error: Connection dropped (ECONNRESET)")
        blocked = self.api_error("invalid_request", "API Error: Request blocked before it reached the API")
        reply = self.assistant({"type": "text", "text": "The form posts twice"})
        unnamed = {"type": "assistant", "isApiErrorMessage": True,
                   "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "API Error"}]}}
        for lines, kind in (([limit], "rate_limit"),
                            ([limit, self.NO_RESPONSE, self.user(self.NOTIFICATION)], "rate_limit"),
                            ([reply, dropped], "server_error"),  # it ended the turn, though Claude had begun
                            ([blocked], "invalid_request"), ([unnamed], ""),
                            ([dropped, reply], None),  # Claude answered after it: no error ended the turn
                            ([limit, self.user("keep going")], None), ([], None)):
            with self.subTest(lines=lines, kind=kind):
                self.path.unlink(missing_ok=True)
                self.write(self.user("Fix the login screen"), *lines)
                self.assertEqual(api_error(str(self.path)), kind)
                # An error's record isn't Claude answering: whether its turn carries on is the error's to say.
                self.assertEqual(reply_began(str(self.path)), lines[-1:] == [reply])

    @staticmethod
    def at(t):
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % int(t % 1 * 1000)

    def test_only_claude_codes_own_wrappers_arent_something_asked(self):   # Rulings 19 and 21
        start = time.time()
        answered = (self.user("Fix the login screen", timestamp=self.at(start - 60)),
                    self.assistant({"type": "text", "text": "Fixed it"}))
        # A prompt of Charles's own can start with a tag: one he typed, the desktop app's around what he pasted, or
        # a reminder Claude Code put before what he typed.
        for prompt in ("<div> is misaligned on the signup screen",
                       '<pasted_content id="x">\nTraceback (most recent call last):\n  File "app.py"\n</pasted_content>',
                       "<system-reminder>\nThe date is 2026-11-27.\n</system-reminder>\nNow fix the build"):
            with self.subTest(prompt=prompt[:24]):
                self.path.unlink(missing_ok=True)
                self.write(*answered, self.user(prompt, timestamp=self.at(start + 1)))
                self.assertFalse(reply_began(str(self.path)))  # his, and not yet answered
                self.assertTrue(asked_since(str(self.path), start, ignore=CONTINUE))
        # What Claude Code wraps in a tag of its own isn't, alone or with others.
        for wrapped in (self.NOTIFICATION, self.REMINDER, "<local-command-caveat>Caveat: the messages below were "
                        "generated by the user while running local commands.</local-command-caveat>",
                        "<command-name>/model</command-name>\n<command-message>model</command-message>\n"
                        "<command-args>opus</command-args>",
                        "<local-command-stdout>Set model to opus</local-command-stdout>",
                        "<local-command-stderr>No such command</local-command-stderr>",
                        "<bash-input>ls</bash-input>", "<bash-stdout>app.py</bash-stdout><bash-stderr></bash-stderr>",
                        "<scheduled-task>\nSummarise yesterday's commits\n</scheduled-task>",
                        "<cross-session-message from=\"relay\">\nThe build is green\n</cross-session-message>",
                        "<artifact-content-authored-by-others>\n# Notes\n</artifact-content-authored-by-others>"):
            with self.subTest(wrapped=wrapped[:24]):
                self.path.unlink(missing_ok=True)
                self.write(*answered, self.user(wrapped, timestamp=self.at(start + 1)))
                self.assertTrue(reply_began(str(self.path)))  # read past, to Claude's answer before it
                self.assertFalse(asked_since(str(self.path), start, ignore=CONTINUE))

    def test_a_prompt_holding_a_line_or_paragraph_separator_is_read_whole(self):   # final review, deferred minor 1
        # Claude Code writes U+2028 and U+2029 inside a record as they are (JSON.stringify doesn't escape them).
        start = time.time()
        for separator in ("\u2028", "\u2029"):
            with self.subTest(separator=hex(ord(separator))):
                prompt = f"Delete the staging database{separator}and push"
                self.path.unlink(missing_ok=True)
                with open(self.path, "w", encoding="utf-8") as stream:
                    for line in (self.user("First prompt", timestamp=self.at(start - 60)),
                                 self.assistant({"type": "text", "text": "Done"}),
                                 {"type": "system", "subtype": "turn_duration"},
                                 self.user(prompt, timestamp=self.at(start + 1))):
                        stream.write(json.dumps(line, ensure_ascii=False) + "\n")
                self.assertIn(separator, self.path.read_text(encoding="utf-8"))
                # Charles stopped it before Claude's first block: nothing answers it, and it's his own prompt.
                self.assertFalse(reply_began(str(self.path)))
                self.assertTrue(asked_since(str(self.path), start, ignore=CONTINUE))
                self.assertTrue(transcript_has(str(self.path), prompt))

    def test_something_asked_since_a_moment_is_read_by_its_time(self):   # Ruling 19
        start = time.time()
        self.assertFalse(asked_since(None, start))
        self.write(self.user("Fix the login screen", timestamp=self.at(start - 60)),  # before the moment
                   self.user("Count to ten"),  # no time: it can't be placed
                   self.user(CONTINUE, timestamp=self.at(start + 1)),  # the one left out
                   self.user([{"type": "text", "text": "[Request interrupted by user]"}], timestamp=self.at(start + 2)),
                   self.user("Caveat: local commands", isMeta=True, timestamp=self.at(start + 2)),
                   {"type": "assistant", "timestamp": self.at(start + 3),
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "Done"}]}})
        self.assertFalse(asked_since(str(self.path), start, ignore=CONTINUE))
        self.assertTrue(asked_since(str(self.path), start))  # the continue message, when nothing is left out
        self.write(self.user("Never mind, fix the signup screen", timestamp=self.at(start + 4)))
        self.assertTrue(asked_since(str(self.path), start, ignore=CONTINUE))
        self.assertFalse(asked_since(str(self.path), start + 5, ignore=CONTINUE))


class BackgroundReadingTests(unittest.TestCase):
    """A chat's background work read a little at a time (background_work): a restart waiting on it asks every few
    seconds, the watch every 2, and a busy chat's transcript grows all the time and runs to a hundred MB."""

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.transcript = Path(folder) / "chat.jsonl"

    @staticmethod
    def parsing():
        """Every line Relay's transcript readers parse (Host.transcripts.record), noted."""
        return mock.patch.object(transcripts, "json", wraps=json)

    @staticmethod
    def parsed(parsing) -> list:
        return [call.args[0] for call in parsing.loads.call_args_list]

    @staticmethod
    def afresh(path: Path, since: float) -> list:
        """What reading the whole transcript afresh says still runs: every line of it parsed, the last too if it
        reads whole before its newline, folded."""
        said = [transcripts.background_said(line) for line in map(transcripts.record, path.read_bytes().split(b"\n"))
                if line is not None]
        return transcripts.background_running(said, since)

    def test_a_second_ask_parses_only_the_lines_written_since(self):   # restart-background
        path = str(self.transcript)
        host_fakes.run_in_background(self.transcript, "a1", agent=True)
        host_fakes.ordinary_turns(self.transcript, PAST_TAIL)
        host_fakes.run_in_background(self.transcript, "a2", agent=True)
        with self.parsing() as parsing:
            self.assertEqual(background_work(path), ["a1", "a2"])
            # Only a line that names background work is parsed at all: the two results, not the 3,500 other lines.
            self.assertEqual(len(self.parsed(parsing)), 2)
            size = self.transcript.stat().st_size
            host_fakes.background_done(self.transcript, "a1")
            host_fakes.ordinary_turns(self.transcript, 16 * 1024)
            host_fakes.run_in_background(self.transcript, "b3")
            written = self.transcript.read_bytes()[size:].decode().splitlines()
            parsing.reset_mock()
            self.assertEqual(background_work(path), ["a2", "b3"])
            self.assertEqual(self.parsed(parsing), [written[0], written[-1]])  # the notification, and b3's result
            parsing.reset_mock()
            self.assertEqual(background_work(path), ["a2", "b3"])  # unchanged: not read again
            self.assertEqual(self.parsed(parsing), [])

    def test_a_replaced_or_shrunk_transcript_is_read_from_the_top(self):   # restart-background
        path = str(self.transcript)
        for agent in ("a1", "a2"):
            host_fakes.run_in_background(self.transcript, agent, agent=True)
        self.assertEqual(background_work(path), ["a1", "a2"])
        # Replaced: another file put in its place, longer, so only its inode says it's another.
        other = self.transcript.with_name("other.jsonl")
        for shell in ("b1", "b2", "b3"):
            host_fakes.run_in_background(other, shell)
        self.assertGreater(other.stat().st_size, self.transcript.stat().st_size)
        os.replace(other, self.transcript)
        self.assertEqual(background_work(path), ["b1", "b2", "b3"])
        # Shrunk: written over where it is, shorter.
        inode = self.transcript.stat().st_ino
        self.transcript.write_text("")
        host_fakes.run_in_background(self.transcript, "c1", agent=True)
        self.assertEqual(self.transcript.stat().st_ino, inode)
        self.assertEqual(background_work(path), ["c1"])

    def test_a_line_still_being_written_is_read_whole_once_it_ends(self):   # restart-background
        path = str(self.transcript)
        host_fakes.ordinary_turns(self.transcript, PAST_TAIL)
        host_fakes.run_in_background(self.transcript, "a1", agent=True)
        whole = self.transcript.read_bytes()
        line = whole[whole.rindex(b"\n", 0, len(whole) - 1) + 1:-1]  # the record of what the call started
        cut = whole.rindex(b'"toolUseResult"')  # partway through it
        self.transcript.write_bytes(whole[:cut])
        with self.parsing() as parsing:
            self.assertEqual(background_work(path), [])  # nothing started, as far as it's written
            parsing.reset_mock()
            with open(self.transcript, "ab") as stream:
                stream.write(whole[cut:])  # the rest of it, as Claude Code's write ends
            self.assertEqual(background_work(path), ["a1"])
            self.assertEqual(self.parsed(parsing), [line.decode()])  # that line whole, once, and nothing before it

    def test_a_changed_since_reads_the_transcript_from_the_top(self):   # restart-background
        path, now = str(self.transcript), time.time()
        host_fakes.run_in_background(self.transcript, "a1", at=now - 100, agent=True)
        host_fakes.ordinary_turns(self.transcript, PAST_TAIL)
        host_fakes.run_in_background(self.transcript, "a2", at=now - 10, agent=True)
        self.assertEqual(background_work(path, now - 200), ["a1", "a2"])
        with self.parsing() as parsing:
            # The chat's program started again: what the one before ran ended with it.
            self.assertEqual(background_work(path, now - 50), ["a2"])
            self.assertEqual(len(self.parsed(parsing)), 2)  # from the top: both results, though nothing was written
            self.assertEqual(background_work(path, now - 200), ["a1", "a2"])

    def test_a_transcript_that_cant_be_read_reads_as_no_work_unless_strict(self):   # restart-background
        self.assertEqual(background_work(None), [])
        self.assertEqual(background_work(str(self.transcript)), [])  # not written yet, strict or not
        self.assertEqual(background_work(str(self.transcript), strict=True), [])
        self.transcript.mkdir()
        self.assertEqual(background_work(str(self.transcript)), [])
        with self.assertRaises(OSError):
            background_work(str(self.transcript), strict=True)

    def test_two_threads_asking_about_the_same_transcript_at_once_get_the_same_answer(self):   # restart-background
        # The daemon's loop, an API request and a move each ask about a chat's background work, on threads of their
        # own: each gets the whole answer, from a reader's first read on.
        path, now = str(self.transcript), time.time()
        for n in range(6):
            host_fakes.run_in_background(self.transcript, f"a{n}", at=now - 60 + n, agent=True)
        host_fakes.background_done(self.transcript, "a2")
        host_fakes.ordinary_turns(self.transcript, PAST_TAIL)
        answers, errors = [], []

        def ask(barrier, since):
            try:
                barrier.wait(10)
                answers.append(background_work(path, since))
            except Exception as error:
                errors.append(error)

        def at_once(since):
            """Eight threads asking at the same moment."""
            answers.clear()
            barrier = threading.Barrier(8)
            threads = [threading.Thread(target=ask, args=(barrier, since)) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
            self.assertEqual(errors, [])
            return answers
        with mock.patch.object(transcripts, "READ_CHUNK", 16 * 1024):  # each read in many, so threads meet in one
            for n in range(5):  # a first read each time: another `since`, as for a program started again
                self.assertEqual(at_once(now - 120 - n), [["a0", "a1", "a3", "a4", "a5"]] * 8)
            self.assertEqual(at_once(now - 124), [["a0", "a1", "a3", "a4", "a5"]] * 8)  # nothing new
            host_fakes.background_done(self.transcript, "a4")
            self.assertEqual(at_once(now - 124), [["a0", "a1", "a3", "a5"]] * 8)  # read on from where it stopped

    def test_it_counts_what_the_whole_transcript_says_however_it_grows(self):   # restart-background
        # Asked as the transcript grows, a write at a time, it counts just what reading the whole of it afresh
        # counts. Relay's other readers read its last 4 KB here, in place of 4 MB, so work soon falls outside them.
        tail, rand, now = 4096, random.Random(1129), time.time()
        since = now - 500
        whole, kinds, done = self.transcript.with_name("whole.jsonl"), {}, set()
        for n in range(200):
            pick = rand.random()
            if pick < 0.3:
                task = f"t{n:03d}"
                kinds[task] = "agent" if rand.random() < 0.6 else "shell"
                at = now - 1000 + n * 8  # the first part before the chat's program started, the rest after
                host_fakes.run_in_background(whole, task, at=at, agent=kinds[task] == "agent")
            elif pick < 0.45 and kinds:
                task = rand.choice(sorted(kinds))
                done.add(task)
                host_fakes.background_done(whole, task, rand.choice(["completed", "failed", "killed", "stopped"]),
                                           rand.choice(["queued", "attached", "turn"]))
            else:
                host_fakes.finish_turn(whole, "x" * rand.randint(10, 1500))
            if n == 120:  # a record after something that isn't JSON, on one line: whole, it doesn't read as one
                started = {"type": "user", "message": {"role": "user", "content": [
                               {"tool_use_id": "toolu_cut", "type": "tool_result", "content": "Async agent launched"}]},
                           "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "t-cut"},
                           "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now))}
                with open(whole, "a") as stream:
                    stream.write("cut" + json.dumps(started) + "\n")
        data = whole.read_bytes()
        starts = [0] + [n + 1 for n, byte in enumerate(data) if byte == 10][:-1]
        # Where the transcript stands at each ask: anywhere, as a write can stop mid-line; a line whole but for its
        # newline, or just begun; and nothing asked across a long stretch of it.
        points = set(rand.sample(range(1, len(data)), 60)) | {start - 1 for start in rand.sample(starts[1:], 20)}
        points |= set(rand.sample(starts[1:], 20)) | {len(data)}
        points = sorted(point for point in points if not len(data) * 0.25 < point < len(data) * 0.6)
        path, found = str(self.transcript), {}

        def grow(check):
            """The transcript written again from nothing, asked about at each point."""
            if self.transcript.exists():
                self.transcript.unlink()
            with mock.patch.object(transcripts, "TRANSCRIPT_TAIL", tail):
                for point in points:
                    with open(self.transcript, "ab") as stream:
                        stream.write(data[self.transcript.stat().st_size if self.transcript.exists() else 0:point])
                    check(point, self.afresh(self.transcript, since))
        grow(lambda point, expected: self.assertEqual(background_work(path, since), [task for task, _ in expected],
                                                      f"at {point} bytes"))
        reader = transcripts.Background(path, since)  # as the watch keeps one for a chat: each one's kind too

        def read(point, expected):
            found[point] = reader.read()
            self.assertEqual(found[point], expected, f"at {point} bytes")
        grow(read)

        # Work started more than the last 4 KB back still counts, and the line that isn't a record never does.
        def start_at(task):  # where the record of the call that started it is
            return data.index(f'"{"agentId" if kinds[task] == "agent" else "backgroundTaskId"}": "{task}"'.encode())
        running = [task for task, _ in found[len(data)]]
        self.assertTrue([task for task in running if start_at(task) < len(data) - tail])
        self.assertNotIn("t-cut", {task for answer in found.values() for task, _ in answer})
        self.assertFalse(set(running) & done)


class ContinuesTests(unittest.TestCase):
    def test_a_chats_continue_messages_are_read_by_their_status(self):
        cfg = host_fakes.make_host(self)
        db = HostDB(cfg.db_path)
        self.addCleanup(db.close)
        sessions = Sessions(db, cfg)
        for pid, session, text, status, created in (("queued", "s1", CONTINUE, "queued", 2.0),
                                                    ("sent", "s1", CONTINUE, "sent", 1.0),
                                                    ("delivered", "s1", CONTINUE, "delivered", 3.0),
                                                    ("failed", "s1", CONTINUE, "failed", 4.0),
                                                    ("typed", "s1", "Fix the login screen", "queued", 5.0),
                                                    ("other-chat", "s2", CONTINUE, "queued", 6.0)):
            db.upsert("prompts", {"id": pid, "session": session, "text": text, "status": status, "created": created})
        self.assertEqual([p["id"] for p in sessions.continues("s1", order="created")], ["sent", "queued"])
        self.assertEqual([p["id"] for p in sessions.continues("s1", ("queued",))], ["queued"])
        self.assertEqual([p["id"] for p in sessions.continues("s2")], ["other-chat"])
        self.assertEqual(sessions.continues("s3"), [])


class ListingTests(unittest.TestCase):
    def setUp(self):
        cfg = host_fakes.make_host(self)
        db = HostDB(cfg.db_path)
        self.addCleanup(db.close)
        self.sessions = Sessions(db, cfg)

    def test_a_program_the_tests_didnt_make_never_holds_a_chat(self):
        # The Mac's own programs (Claude's apps and sessions) have words like `auto` and `open` in their arguments,
        # which a test's short chat ID collides with. One that no test made, an orphan of launchd's, doesn't hold it.
        script = Path(tempfile.mkdtemp()) / "claude"
        self.addCleanup(shutil.rmtree, script.parent, True)
        script.write_text("import time\ntime.sleep(60)\n")
        shown = subprocess.run(["/bin/sh", "-c", f"{sys.executable} {script} --resume zz-foreign >/dev/null 2>&1 & echo $!"],
                               capture_output=True, text=True, check=True)
        foreign = int(shown.stdout)
        self.addCleanup(lambda: os.kill(foreign, signal.SIGKILL))
        host_fakes.wait_until(lambda: any(found.pid == foreign for found in processes.listing()))
        self.assertIsNone(self.sessions.holder("zz-foreign"))
        held = host_fakes.hold_conversation(self, "zz-ours")
        self.assertEqual(self.sessions.holder("zz-ours"), held.pid)

    def test_a_pass_over_many_chats_lists_the_minis_programs_once(self):   # /simplify D6
        with mock.patch.object(processes, "listing", wraps=processes.listing) as listing:
            self.sessions.holder("a")
            self.sessions.holder("b")
            self.assertEqual(listing.call_count, 2)  # outside a pass, each look lists them
            with self.sessions.one_listing():
                self.sessions.holder("a")
                with self.sessions.one_listing():  # a pass inside it shares its listing
                    self.sessions.holder("b")
                self.assertEqual(listing.call_count, 3)
                self.sessions._relist()  # as once Relay starts a program
                self.sessions.holder("c")
                self.assertEqual(listing.call_count, 4)
            self.sessions.holder("d")
            self.assertEqual(listing.call_count, 5)

    def test_a_wait_in_a_pass_sees_another_program_let_go(self):   # /simplify D6
        holder = host_fakes.hold_conversation(self, "4c1e9b7d-letting-go")
        threading.Timer(0.5, holder.kill).start()
        with self.sessions.one_listing():
            self.assertEqual(self.sessions.holder("4c1e9b7d-letting-go"), holder.pid)
            self.assertIsNone(self.sessions.still_held({"id": "4c1e9b7d-letting-go"}, time.monotonic() + 10))


class DeliverTests(unittest.TestCase):
    def test_with_nothing_to_paste_or_confirm_deliver_takes_no_lock(self):   # /simplify D7: four times a second
        cfg = host_fakes.make_host(self)
        db = HostDB(cfg.db_path)
        self.addCleanup(db.close)
        sessions = Sessions(db, cfg)
        db.upsert("prompts", {"id": "done", "session": "s1", "text": CONTINUE, "status": "delivered", "created": 1.0})
        with mock.patch("Host.sessions.exclusive", wraps=exclusive) as lock:
            self.assertEqual(sessions.deliver(), [])
            lock.assert_not_called()
            db.upsert("prompts", {"id": "waits", "session": "s1", "text": CONTINUE, "status": "queued",
                                  "created": 2.0})
            self.assertEqual(sessions.deliver(), [])  # its chat is gone: nothing is pasted
            lock.assert_called_once_with(cfg, blocking=False)


class RecordedProgramTests(unittest.TestCase):
    def test_a_recorded_pid_another_program_has_now_is_never_signalled(self):   # /simplify D5
        # The pid Relay recorded has gone to another program since, one that leads a process group of its own, as
        # Relay's own programs do: only its start time tells it from Relay's.
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
        self.addCleanup(lambda: (other.kill(), other.wait()))
        host_fakes.wait_until(lambda: processes.started(other.pid))
        row = {"id": "s1", "pid": other.pid, "pid_start": "Thu Jan  1 09:00:00 2026"}
        self.assertTrue(Sessions._kill_recorded(row, 1.0))  # Relay's program is gone
        self.assertIsNone(other.poll())  # and the other one was never told to end


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class SessionsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        self.plans.add("a", "Plan A")
        host_fakes.sign_in(self.cfg, "a")
        self.ingest = Ingest(self.db, self.cfg)
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans, sync=self.ingest.poll)  # as the daemon
        self.sessions.settle = 0.2
        self.project = self.cfg.test_tmp / "projects" / "gleam"
        self.project.mkdir(parents=True)

    def pump(self):
        self.ingest.poll()
        self.sessions.deliver()

    def wait(self, condition, message, timeout=15.0):
        def check():
            self.pump()
            return condition()
        return host_fakes.wait_until(check, timeout=timeout, interval=0.05, message=message)

    def state(self, sid):
        return self.db.get("sessions", sid)["state"]

    def wait_state(self, sid, state):
        self.wait(lambda: self.state(sid) == state, f"session never became {state} (it's {self.state(sid)})")

    def wait_prompt(self, prompt_id, status):
        self.wait(lambda: self.db.get("prompts", prompt_id)["status"] == status,
                  f"prompt {prompt_id} never became {status} (it's {self.db.get('prompts', prompt_id)['status']})")

    def states(self, sid):
        return [e["data"]["state"] for e in self.db.events_after(0, 10000)
                if e["session"] == sid and e["type"] == "session.state"]

    def launches(self, sid, count=None):
        """The fake's launch lines for a session, waiting until there are `count` of them."""
        found = lambda: [c for c in host_fakes.calls(self.cfg, "session") if c["session"] == sid]
        if count is not None:
            host_fakes.wait_until(lambda: len(found()) >= count, message=f"{sid} wasn't started {count} times")
        return found()

    def remote_chat(self, sid, state="idle", age=0.0, **fields):
        """A chat the project's Remote Control server started, its transcript on disk, last active `age` seconds ago."""
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.touch()
        t = time.time() - age
        self.db.upsert("sessions", dict({"id": sid, "plan": "a", "cwd": str(self.project), "state": state,
                                         "created": t, "updated": t, "last_start": t, "last_activity": t,
                                         "transcript": str(transcript), "remote": "server"}, **fields))

    def window_chat(self, sid):
        """A Remote Control chat back in a window of its own, as a move or Resume brings one, once it's idle. Its
        program's pid."""
        self.remote_chat(sid, state="parked")
        self.sessions.resume(sid)
        self.wait_state(sid, "idle")
        return self.db.get("sessions", sid)["pid"]

    def last_active(self, sid, seconds_ago):
        """The chat's last prompt or reply in Claude's apps was this long ago."""
        self.db.upsert("sessions", {"id": sid, "last_activity": time.time() - seconds_ago})

    def end_program(self, sid):
        """The session's program dies without a word, as in a crash."""
        pid = self.db.get("sessions", sid)["pid"]
        os.kill(pid, signal.SIGKILL)
        host_fakes.wait_until(lambda: not alive(pid) and not self.tmux.alive(sid))

    def prompts_to(self, sid):
        """What the session's programs were sent, in order."""
        return [c["text"] for c in host_fakes.calls(self.cfg, "prompt") if c["env"]["RELAY_SESSION"] == sid]

    def ask(self, sid, text):
        """A prompt Charles sends the chat from Claude's apps, which its program takes as typed input."""
        self.tmux.paste(sid, text)
        self.tmux.enter(sid)

    def test_a_chat_window_runs_claude_under_the_plans_config_dir(self):
        sid = host_fakes.chat_window(self.sessions, self.project, model="opus")
        row = self.db.get("sessions", sid)
        self.assertEqual((row["plan"], row["cwd"], row["state"], row["remote"]),
                         ("a", str(self.project.resolve()), "starting", "window"))
        (call,) = host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"))
        # Resumed, the conversation keeps the model Claude Code saved with it, which --model would override.
        self.assertEqual(call["argv"], ["--resume", sid, "--remote-control", "--permission-mode",
                                        "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        self.assertEqual(call["env"]["RELAY_SESSION"], sid)
        self.assertLessEqual(set(call["env"]), ALLOWED_ENV)  # a clean environment, no inherited sign-in
        self.assertEqual(Path(call["cwd"]).resolve(), self.project.resolve())
        self.assertEqual(row["pid"], call["pid"])
        self.assertTrue(row["pid_start"])
        self.wait_state(sid, "idle")
        trusted = json.loads((self.cfg.plan_dir("a") / ".claude.json").read_text())["projects"]
        self.assertTrue(trusted[str(self.project.resolve())]["hasTrustDialogAccepted"])
        # A folder that has gone, or a plan Relay doesn't have, is refused before anything starts.
        self.assertTrue(self.sessions.stop(sid))
        self.db.upsert("sessions", {"id": "moved-away", "plan": "a", "cwd": str(self.cfg.test_tmp / "missing"),
                                    "state": "parked", "created": 1.0, "updated": 1.0, "remote": "window"})
        for chat, plan in (("moved-away", None), (sid, "nope")):
            with self.subTest(chat=chat, plan=plan), self.assertRaises(HostError):
                self.sessions.resume(chat, plan)
        self.assertEqual(len(host_fakes.calls(self.cfg, "session")), 1)

    def test_a_continue_message_is_queued_once_under_its_id(self):
        sid = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(sid, "idle")
        first = self.sessions.queue_continue(sid, "p1")
        self.assertEqual(first, {"id": "p1", "status": "queued"})
        self.assertEqual(self.sessions.queue_continue(sid, "p1"), first)
        self.assertEqual(len(self.db.rows("prompts")), 1)
        self.wait_prompt("p1", "delivered")
        self.assertEqual(self.sessions.queue_continue(sid, "p1"), {"id": "p1", "status": "delivered"})
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual([c["text"] for c in host_fakes.calls(self.cfg, "prompt")], [CONTINUE])
        statuses = [e["data"]["status"] for e in self.db.events_after(0, 10000)
                    if e["type"] == "prompt.status" and e["data"]["id"] == "p1"]
        self.assertEqual(statuses, ["queued", "sent", "delivered"])
        with self.assertRaises(HostError) as raised:
            self.sessions.queue_continue("no-such-session", "p2")
        self.assertEqual(raised.exception.status, 404)

    def test_a_continue_message_waits_for_its_window_to_start(self):
        host_fakes.set_mode(self.cfg, hold_turn=True)
        sid = host_fakes.chat_window(self.sessions, self.project)
        self.sessions.queue_continue(sid, "p1")
        self.sessions.deliver()  # still starting: nothing is pasted yet
        self.assertEqual(self.db.get("prompts", "p1")["status"], "queued")
        self.wait_prompt("p1", "delivered")
        self.assertEqual((self.state(sid), self.prompts_to(sid)), ("running", [CONTINUE]))

    def test_a_prompt_the_chat_window_left_queued_is_never_pasted(self):   # E14 (Task 14 review I2)
        self.remote_chat("old", state="parked")
        typed = time.time() - 3 * 86400  # in Relay for Mac's chat window, three days ago
        for status in ("queued", "sent"):
            self.db.upsert("prompts", {"id": f"p-{status}", "session": "old", "text": "Delete the staging database",
                                       "status": status, "created": typed, "sent": typed if status == "sent" else None,
                                       "delivered": None})
        self.sessions.resume("old")  # python3 -m Host resume, as a notice tells Charles to run
        self.wait_state("old", "idle")
        for _ in range(40):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts_to("old"), [])  # the one prompt Relay pastes is its continue message
        # Relay Host's start fails what's left, so nothing ever counts them as on their way.
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.sessions.fail_leftovers(), ["p-queued"])  # the sent one failed unconfirmed meanwhile
        self.assertIn("failed 1 prompt(s) the chat window had queued", logged.output[0])
        self.assertEqual({p["id"]: p["status"] for p in self.db.rows("prompts")},
                         {"p-queued": "failed", "p-sent": "failed"})
        self.assertEqual(self.host_notices(), [])

    def test_a_waiting_prompt_never_starts_a_session_at_rest(self):
        # Only a resume by hand starts one again. The prompts Relay pastes are its own continue messages, and one left
        # waiting for a program that has ended belonged to that program.
        sid = host_fakes.chat_window(self.sessions, self.project, model="opus")
        self.wait_state(sid, "idle")
        self.assertTrue(self.sessions.stop(sid))
        self.assertEqual(self.state(sid), "parked")
        self.db.upsert("prompts", {"id": "p1", "session": sid, "text": CONTINUE, "status": "queued",
                                   "created": time.time(), "sent": None, "delivered": None})
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.state(sid), len(self.launches(sid))), ("parked", 1))
        self.sessions.resume(sid)
        launches = [c["argv"] for c in self.launches(sid, 2)]
        self.assertEqual([argv[:2] for argv in launches], [["--resume", sid], ["--resume", sid]])
        self.assertEqual(["--model" in argv for argv in launches], [False, False])  # it keeps the model it was saved with

    def test_a_conversation_whose_transcript_is_gone_isnt_started_as_an_empty_one(self):   # final review, minor
        # `--resume` has nothing to bring back without its transcript, and `--session-id` would start an empty
        # conversation in bypass under the same ID. A resume by hand says why, and nothing starts.
        self.remote_chat("deleted", state="parked")
        os.unlink(self.db.get("sessions", "deleted")["transcript"])
        self.db.upsert("sessions", {"id": "unrecorded", "plan": "a", "cwd": str(self.project), "state": "parked",
                                    "created": 1.0, "updated": 1.0, "remote": "window"})  # its transcript never known
        for sid in ("deleted", "unrecorded"):
            with self.subTest(sid=sid):
                with self.assertRaises(HostError) as refused:
                    self.sessions.resume(sid)
                self.assertEqual((str(refused.exception), refused.exception.status), (
                    "Relay can't find this conversation's transcript, so it couldn't bring it back.", 409))
                self.assertEqual(self.state(sid), "parked")
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_a_resume_by_hand_waits_for_a_move_or_a_restart_under_way(self):   # final review, Minor 3
        # Between a move's journal and its end, a chat started by hand would run where the journal doesn't know it,
        # on the plan before.
        self.remote_chat("7e1d2c3b-later", state="parked")
        self.db.upsert("transfers", {"id": "tr_open", "target": "a", "phase": "stopping", "started": time.time(),
                                     "finished": None, "data": {"from": "a", "relaunch": True, "sessions": []}})
        with self.assertRaises(HostError) as refused:
            self.sessions.resume("7e1d2c3b-later")
        self.assertEqual((str(refused.exception), refused.exception.status), (
            "A move, or a restart of Claude Code, is under way. Try again once it's done.", 409))
        self.assertEqual((self.state("7e1d2c3b-later"), self.launches("7e1d2c3b-later")), ("parked", []))
        self.db.upsert("transfers", {"id": "tr_open", "finished": time.time()})  # it's done
        self.sessions.resume("7e1d2c3b-later")
        self.assertEqual(len(self.launches("7e1d2c3b-later", 1)), 1)

    def test_a_chat_brought_back_by_hand_waits_for_another_program_to_close_it(self):
        # One an earlier Relay listed from the Claude home, say, which the mini's Claude app has open. Brought back by
        # hand while another program has it, or while Relay can't check, it's refused, so it never has two writers.
        # The command says why, and nothing else does.
        self.remote_chat("listed", state="parked")
        for holder, refused in ((4242, (HELD, 409)), (UNLISTED, (UNCHECKED, 503))):
            with self.subTest(holder=holder), \
                    mock.patch.object(self.sessions, "holder", lambda claude_id: holder if claude_id == "listed" else None):
                with self.assertRaises(HostError) as caught:
                    self.sessions.resume("listed")
                self.assertEqual((str(caught.exception), caught.exception.status), refused)
        self.assertEqual([e for e in self.db.events_after(0, 10000) if e["type"] == "notice"], [])
        self.assertEqual(self.launches("listed"), [])
        # Closed there, it starts.
        self.sessions.resume("listed")
        self.assertEqual(self.launches("listed", 1)[0]["argv"][:3], ["--resume", "listed", "--remote-control"])

    def test_stop_confirms_the_process_is_gone(self):
        sid = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(sid, "idle")
        pid = self.db.get("sessions", sid)["pid"]
        self.assertTrue(self.sessions.stop(sid))
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        row = self.db.get("sessions", sid)
        self.assertEqual((row["pid"], row["state"]), (None, "parked"))
        # One conversation never has two programs: a session whose program runs can't be started again.
        other = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(other, "idle")
        with self.assertRaises(HostError) as raised:
            self.sessions.resume(other)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(len(host_fakes.calls(self.cfg, "session")), 2)
        # A program that ignores SIGTERM is killed, and only then is the stop confirmed.
        host_fakes.set_mode(self.cfg, ignore_term=True)
        stubborn = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(stubborn, "idle")
        stubborn_pid = self.db.get("sessions", stubborn)["pid"]
        self.assertTrue(self.sessions.stop(stubborn, timeout=1.0))
        with self.assertRaises(ProcessLookupError):
            os.kill(stubborn_pid, 0)

    def test_a_chat_quiet_for_more_than_three_days_whose_program_ends_rests(self):
        idle = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(idle, "idle")
        host_fakes.set_mode(self.cfg, hold_turn=True)
        busy = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(busy, "idle")
        self.ask(busy, "long job")
        self.wait_state(busy, "running")
        for sid in (idle, busy):
            self.last_active(sid, 4 * 86400)
            os.kill(self.db.get("sessions", sid)["pid"], signal.SIGKILL)
        host_fakes.wait_until(lambda: not self.tmux.alive(idle) and not self.tmux.alive(busy))
        self.sessions.reap()
        self.assertEqual((self.state(idle), self.state(busy)), ("parked", "stopped"))
        # Every screen hears of it, with how to bring it back, and which chat waits.
        notices = [(e["session"], e["data"]) for e in self.db.events_after(0, 10000) if e["type"] == "notice"]
        self.assertEqual(notices, [(None, {"level": "warn", "chat": busy, "text": (
            f"Claude Code stopped mid-turn in gleam: long job. Bring it back on the mini with: python3 -m Host resume "
            f"{busy[:8]}")})])
        # A screen that connects later is told too, until it runs again.
        self.assertEqual(self.waiting(), [busy])
        # Nothing starts it on its own: a stopped session waits to be brought back by hand, even with a continue
        # message waiting for it.
        self.sessions.queue_continue(busy, "p2")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.state(busy), len(self.launches(busy))), ("stopped", 1))

    def test_a_continue_message_that_never_reaches_claude_code_is_told_on_every_screen(self):
        self.sessions.confirm_seconds = 0.5
        self.window_chat("lost")
        host_fakes.set_mode(self.cfg, lose_prompts=True)  # it never arrives at all
        self.sessions.queue_continue("lost", "p-continue")
        self.wait_prompt("p-continue", "failed")
        self.assertEqual(self.host_notices(), [
            "Claude's reply in gleam was cut off and didn't carry on: Relay's continue message didn't reach Claude "
            "Code. Ask Claude to continue if you still want it."])
        self.assertEqual(len(host_fakes.calls(self.cfg, "lost")), 1)  # never pasted again

    def test_a_continue_message_no_hook_reported_is_checked_against_the_transcript(self):
        self.sessions.confirm_seconds = 0.5
        host_fakes.set_mode(self.cfg, drop_prompts=True)  # it reaches the transcript, but no hook says so
        sid = host_fakes.chat_window(self.sessions, self.project)
        self.wait_state(sid, "idle")
        self.sessions.queue_continue(sid, "p1")
        self.wait_prompt("p1", "delivered")
        self.assertEqual([e for e in self.db.events_after(0, 10000) if e["type"] == "notice"], [])

    def test_a_chat_a_server_runs_is_left_to_its_hooks(self):
        # Its program runs inside the Remote Control server, out of Relay's sight, so its hooks say whether it runs:
        # reaping leaves it alone, and Resume refuses it.
        self.remote_chat("chat-1", state="running")
        self.assertEqual(self.sessions.reap(), [])
        self.assertEqual(self.state("chat-1"), "running")
        with self.assertRaises(HostError) as refused:
            self.sessions.resume("chat-1")
        self.assertEqual(refused.exception.status, 409)
        # Once its hooks say it ended, it comes back in a window of its own, in Remote Control under the plan.
        set_state(self.db, "chat-1", "stopped")
        self.sessions.resume("chat-1")
        (call,) = host_fakes.wait_until(lambda: host_fakes.calls(self.cfg, "session"))
        self.assertEqual(call["argv"], ["--resume", "chat-1", "--remote-control", "--permission-mode",
                                        "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        self.assertEqual((call["env"]["RELAY_SESSION"], call["env"]["CLAUDE_CONFIG_DIR"]),
                         ("chat-1", str(self.cfg.plan_dir("a"))))
        self.assertEqual(Path(call["cwd"]).resolve(), self.project.resolve())
        row = self.db.get("sessions", "chat-1")
        self.assertEqual((row["remote"], row["plan"]), ("window", "a"))
        self.wait_state("chat-1", "idle")  # its hooks come through the Remote Control settings
        self.assertIn("/remote-control is active", self.tmux.capture("chat-1"))

    def test_close_idle_closes_only_windows_idle_three_days(self):
        pids = {sid: self.window_chat(sid) for sid in ("quiet", "recent", "busy", "unanswered")}
        host_fakes.set_mode(self.cfg, first_think=True)
        for sid in ("busy", "unanswered"):  # a turn under way, its reply not begun
            self.ask(sid, "Count to three thousand")
            self.wait_state(sid, "running")
        # Charles stops one before Claude's first reply: no hook and no mark say so, but its screen shows Claude idle
        # at its prompt (Ruling 21).
        self.tmux.send_keys("unanswered", "Escape")
        host_fakes.wait_until(lambda: "\u276f Count to three thousand" in self.tmux.capture("unanswered", lines=0))
        self.remote_chat("served")  # its server runs it, so it ends with the server, never on its own
        for sid, days in (("quiet", 3.1), ("recent", 2.9), ("busy", 4), ("unanswered", 4), ("served", 4)):
            self.last_active(sid, days * 86400)
        self.assertEqual(self.sessions.close_idle(), ["quiet", "unanswered"])
        self.assertEqual((self.state("quiet"), self.state("unanswered")), ("parked", "parked"))
        self.assertFalse(alive(pids["quiet"]) or alive(pids["unanswered"]))
        self.assertIsNone(self.tmux.window("quiet"))  # its window is closed
        self.assertEqual([self.state(sid) for sid in ("recent", "busy", "served")], ["idle", "running", "idle"])
        self.assertTrue(all(self.tmux.alive(sid) for sid in ("recent", "busy")))
        self.last_active("quiet", 4 * 86400)
        self.assertEqual(self.sessions.close_idle(), [])  # once parked, it's left alone
        # The conversation stays on disk, and Resume brings it back in Remote Control, its three days begun again.
        self.sessions.resume("quiet")
        self.assertEqual(self.launches("quiet", 2)[-1]["argv"][:3], ["--resume", "quiet", "--remote-control"])
        self.assertEqual(self.sessions.close_idle(), [])

    def stop_turn_from_the_phone(self, sid, prompt):
        """Charles starts a turn in the chat window and then stops it in Claude's apps: Claude Code runs no hook for
        that, so the chat's hooks still say running, and it marks the transcript instead."""
        host_fakes.set_mode(self.cfg, hold_turn=True)
        self.ask(sid, prompt)
        self.wait_state(sid, "running")
        self.tmux.send_keys(sid, "Escape")
        host_fakes.wait_until(lambda: [c for c in host_fakes.calls(self.cfg, "escape") if c["argv"][1] == sid])
        host_fakes.set_mode(self.cfg)
        self.pump()
        self.assertEqual(self.state(sid), "running")

    def test_a_window_whose_turn_was_stopped_comes_back_without_carrying_on(self):
        self.window_chat("stopped")
        self.stop_turn_from_the_phone("stopped", "Delete the old migrations")
        self.end_program("stopped")
        self.assertEqual(self.sessions.reap(), [])  # it crashed within the day, so it comes back
        self.assertEqual(self.launches("stopped", 2)[-1]["argv"][:3], ["--resume", "stopped", "--remote-control"])
        self.wait_state("stopped", "idle")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts_to("stopped"), ["Delete the old migrations"])  # nothing told it to go on
        self.assertEqual(self.db.rows("prompts"), [])  # nor was any continue message queued

    def test_close_idle_leaves_a_window_whose_background_work_still_runs(self):   # 2026-12-03
        # Quiet for four days, but an agent Claude started in the background still runs there: closing the window
        # would stop it at a moment Charles didn't choose. Once it's done, the window closes as any other.
        pid = self.window_chat("watching")
        transcript = Path(self.db.get("sessions", "watching")["transcript"])
        host_fakes.run_in_background(transcript, "a-watch", agent=True)
        self.db.upsert("sessions", {"id": "watching", "launched": time.time() - 5 * 86400})
        self.last_active("watching", 4 * 86400)
        self.assertEqual(self.sessions.close_idle(), [])
        self.assertTrue(alive(pid))
        host_fakes.background_done(transcript, "a-watch")
        self.assertEqual(self.sessions.close_idle(), ["watching"])

    def test_close_idle_closes_a_window_whose_turn_was_stopped(self):
        self.window_chat("stopped")
        self.stop_turn_from_the_phone("stopped", "Delete the old migrations")
        self.last_active("stopped", 3.1 * 86400)
        self.assertEqual(self.sessions.close_idle(), ["stopped"])
        self.assertEqual(self.state("stopped"), "parked")
        self.assertIsNone(self.tmux.window("stopped"))

    def test_the_chat_windows_sessions_come_back_as_chat_windows(self):   # C1 (hunt 2B)
        # One of the sessions the chat window started, at rest, as an older host left it: no Remote Control row, in
        # a permission mode of its own.
        self.remote_chat("own", state="parked", remote=None, permission_mode="acceptEdits")
        HostDB(self.cfg.db_path)  # the upgraded host opens the store
        self.assertEqual(self.db.get("sessions", "own")["remote"], "window")
        # Brought back by hand, it's a Remote Control chat window, as every session Relay runs is now.
        self.sessions.resume("own")
        (launch,) = self.launches("own", 1)
        self.assertEqual(launch["argv"], ["--resume", "own", "--remote-control", "--permission-mode",
                                          "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        self.wait_state("own", "idle")
        # A turn Charles stops from his phone is over, as in any chat window, so nothing carries it on.
        self.stop_turn_from_the_phone("own", "Delete the old migrations")
        self.assertFalse(self.sessions.turn_open(self.db.get("sessions", "own")))
        self.assertEqual(self.state("own"), "idle")
        # Three days with nothing from him, and its window closes.
        self.last_active("own", 3.1 * 86400)
        self.assertEqual(self.sessions.close_idle(), ["own"])
        self.assertEqual(self.state("own"), "parked")

    def test_a_session_the_chat_window_started_waits_for_charles_as_any_chat_does(self):   # C1 (hunt 2B)
        # Its program, which an earlier Relay started, ended mid-turn while the host was being upgraded, four days
        # after its last prompt: as a chat window, it rests stopped, and every screen is told how to bring it back.
        self.remote_chat("own", state="running", age=4 * 86400, remote=None, permission_mode="acceptEdits")
        HostDB(self.cfg.db_path)  # the upgraded host opens the store
        self.assertEqual(self.sessions.revive(), [])
        self.assertEqual(self.state("own"), "stopped")
        self.assertEqual(self.host_notices(), [
            "Claude Code stopped mid-turn in gleam. Bring it back on the mini with: python3 -m Host resume own"])
        self.assertEqual(self.waiting(), ["own"])
        # Brought back by hand, in Remote Control, it waits no more.
        self.sessions.resume("own")
        self.assertEqual(self.launches("own", 1)[0]["argv"][:3], ["--resume", "own", "--remote-control"])
        self.assertEqual(self.waiting(), [])

    def from_another_program(self, sid, event, **data):
        """A hook for this conversation from a program other than Relay's window for it, such as one of Relay's
        servers taking it up: Host/hook.py spools it with no RELAY_SESSION."""
        record = {"t": time.time(), "event": event, "relay": None, "config": str(self.cfg.plan_dir("a")),
                  "data": dict(session_id=sid, hook_event_name=event, **data)}
        with open(self.cfg.spool / f"{sid}.jsonl", "a") as stream:
            stream.write(json.dumps(record) + "\n")

    def host_notices(self):
        return [e["data"]["text"] for e in self.db.events_after(0, 10000) if e["type"] == "notice" and not e["session"]]

    def waiting(self):
        """The chats whose notices a screen that connects now is shown: those that wait for Charles."""
        return [notice["data"]["chat"] for notice in self.sessions.notices() if notice["data"].get("chat")]

    def test_a_chat_another_program_takes_up_is_left_to_it(self):
        self.window_chat("taken")
        self.assertTrue(self.sessions.stop("taken"))  # it ends, as after /exit or the idle close
        self.tmux.kill_window("taken")
        self.from_another_program("taken", "SessionStart", source="resume", cwd=str(self.project))
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.ingest.poll()
        self.assertIn("another program took up taken", logged.output[0])
        self.assertEqual(self.sessions.reap(), [])
        time.sleep(0.5)  # a program started for it would have logged its launch by now
        self.assertEqual(len(self.launches("taken")), 1)
        row = self.db.get("sessions", "taken")
        self.assertEqual((row["remote"], row["state"]), ("server", "idle"))  # it follows the other program's hooks
        with self.assertRaises(HostError) as refused:
            self.sessions.resume("taken")
        self.assertEqual(refused.exception.status, 409)

    def test_relays_window_gives_way_to_another_program_on_its_chat(self):
        pid = self.window_chat("taken")
        self.sessions.queue_continue("taken", "p-held")
        self.from_another_program("taken", "UserPromptSubmit", prompt="Fix the coupon bug")
        with self.assertLogs("relay.host", "WARNING"):
            self.ingest.poll()
        self.assertEqual(self.host_notices(), [])  # nothing is said of Relay's window until it has closed
        self.sessions.reap()
        host_fakes.wait_until(lambda: not alive(pid), message="Relay's window for the chat never stopped")
        self.assertIsNone(self.tmux.window("taken"))
        row = self.db.get("sessions", "taken")
        self.assertEqual((row["remote"], row["state"], row["pid"]), ("server", "running", None))
        self.assertEqual(self.db.get("prompts", "p-held")["status"], "failed")  # never pasted anywhere
        self.assertEqual(self.prompts_to("taken"), [])
        self.assertEqual(self.host_notices(), ["gleam: Fix the coupon bug was opened in another program on the mini, "
                                               "so Relay closed its own window for it."])
        # The last words of Relay's own program say nothing of the chat the other one runs.
        host_fakes.spool_hook(self.cfg, "taken", "SessionEnd", reason="other")
        self.ingest.poll()
        self.assertEqual(self.state("taken"), "running")
        self.assertEqual(self.sessions.reap(), [])

    def test_relays_window_that_wont_give_way_says_so_once(self):
        pid = self.window_chat("taken")
        self.from_another_program("taken", "UserPromptSubmit", prompt="Fix the coupon bug")
        with self.assertLogs("relay.host", "WARNING"):
            self.ingest.poll()
        with mock.patch.object(self.tmux, "stop", return_value=False), self.assertLogs("relay.host", "WARNING"):
            self.assertEqual((self.sessions.reap(), self.sessions.reap()), ([], []))
        self.assertTrue(alive(pid))
        self.assertEqual(self.host_notices(), [
            "gleam: Fix the coupon bug was opened in another program on the mini, but Relay's own window for it won't "
            "close, so both have it open. Relay keeps trying. See it with: python3 -m Host attach taken"])
        self.sessions.reap()  # and once it gives way, Charles is told that too
        host_fakes.wait_until(lambda: not alive(pid), message="Relay's window for the chat never stopped")
        self.assertEqual(self.host_notices()[1:], ["gleam: Fix the coupon bug was opened in another program on the "
                                                   "mini, so Relay closed its own window for it."])

    def test_a_late_hook_from_the_program_before_leaves_a_chat_window_alone(self):
        self.window_chat("moved")
        # After a move, the program its server ran for it ends a moment late.
        self.from_another_program("moved", "Stop", last_assistant_message="Done")
        self.from_another_program("moved", "SessionEnd", reason="other")
        self.ingest.poll()
        row = self.db.get("sessions", "moved")
        self.assertEqual((row["state"], row["remote"]), ("idle", "window"))
        self.end_program("moved")  # when the window's own program crashes, it comes back
        self.assertEqual(self.sessions.reap(), [])
        self.assertEqual(len(self.launches("moved", 2)), 2)

    def test_only_a_claude_that_names_the_conversation_holds_it(self):
        sid = "c41f0b2e-open"
        for args in ([sys.executable, "-c", "import time; time.sleep(60)", "--resume", sid, "~/.claude"],  # not claude
                     ["/bin/sh", "-c", f"sleep 60; echo {sid} ~/.claude/projects"],  # a shell mentioning it
                     [sys.executable, "-c", "import time; time.sleep(60)", "claude", "--resume", sid + "-not"]):
            others = subprocess.Popen(args)
            self.addCleanup(lambda others=others: (others.kill(), others.wait()))
        self.assertIsNone(self.sessions.holder(sid))
        holder = host_fakes.hold_conversation(self, sid)
        self.assertEqual(self.sessions.holder(sid), holder.pid)

    def test_a_listing_that_fails_never_reads_as_nobody_holding_a_conversation(self):
        self.remote_chat("unlisted", state="parked")
        with mock.patch.dict(os.environ, {"PATH": host_fakes.failing_ps(self) + ":" + os.environ["PATH"]}), \
                self.assertLogs("relay.host", "WARNING"):
            self.assertTrue(self.sessions.holder("unlisted"))
            with self.assertRaises(HostError) as refused:
                self.sessions.resume("unlisted")
            self.assertEqual((str(refused.exception), refused.exception.status),
                             ("Relay couldn't check whether another program on the mini has this conversation open. "
                              "Try again in a moment.", 503))
            self.assertEqual(self.sessions.still_held(self.db.get("sessions", "unlisted"), time.monotonic()),
                             "Relay couldn't check whether another program has it open.")
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_a_chat_relay_cant_check_waits_to_be_brought_back_by_hand_and_says_why(self):
        self.window_chat("unchecked")
        self.sessions.settle = 30.0  # a move's continue message is still waiting when its program ends
        self.sessions.queue_continue("unchecked", "p-continue")
        self.end_program("unchecked")
        # ps answers for one program, but its listing of them all times out, as on a loaded Mac.
        listing_fails = host_fakes.tool(self, "ps", 'case "$1" in -axo) echo "ps: sysctl: Operation timed out" >&2; '
                                                    'exit 1;; esac\nexec /bin/ps "$@"')
        with mock.patch.dict(os.environ, {"PATH": listing_fails + ":" + os.environ["PATH"]}), \
                self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.sessions.reap(), ["unchecked"])  # it rests instead of coming back
        self.assertIn("unchecked rests as parked: Relay couldn't list the mini's programs to see whether another has it "
                      "open", "\n".join(logged.output))  # review, Minor 8
        self.assertEqual((self.state("unchecked"), len(self.launches("unchecked"))), ("parked", 1))
        self.assertEqual(self.db.get("prompts", "p-continue")["status"], "failed")
        # One notice says it all, its cut-off turn too.
        self.assertEqual(self.host_notices(), [
            "Relay couldn't check whether another program on the mini has gleam open, so it didn't start it again, "
            "and its cut-off turn won't carry on. Try again on the mini with: python3 -m Host resume unchecke"])
        self.assertEqual(self.waiting(), ["unchecked"])
        self.sessions.resume("unchecked")  # once ps answers again
        self.assertEqual(len(self.launches("unchecked", 2)), 2)

    def test_a_ps_that_says_nothing_never_reads_as_a_program_gone(self):
        # The session's window went with a tmux server that went away; the program Relay recorded runs on. A ps that
        # exits 1 saying nothing would read as no such program, and Resume would start a second one.
        program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (program.kill(), program.wait()))
        host_fakes.wait_until(lambda: processes.started(program.pid))
        self.db.upsert("sessions", {"id": "lost", "plan": "a", "cwd": str(self.project), "state": "parked",
                                    "created": 1.0, "updated": 1.0, "pid": program.pid,
                                    "pid_start": processes.started(program.pid)})
        with mock.patch.dict(os.environ, {"PATH": host_fakes.tool(self, "ps", "exit 1") + ":" + os.environ["PATH"]}):
            with self.assertRaises(HostError) as refused:
                self.sessions.resume("lost")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         ("This session's program is still running.", 409))
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_a_chat_another_program_has_open_is_never_started_twice(self):
        sid = "5e1c9a43-held"
        self.window_chat(sid)
        self.end_program(sid)  # it crashes, and meanwhile Charles has the conversation open in a terminal
        holder = host_fakes.hold_conversation(self, sid)
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.sessions.reap(), [sid])  # it rests instead of coming back
        self.assertIn("open in another program", logged.output[0])
        time.sleep(0.5)  # a program started for it would have logged its launch by now
        self.assertEqual((len(self.launches(sid)), self.state(sid)), (1, "parked"))
        self.assertIn("is open in another program on the mini", self.host_notices()[-1])
        with self.assertRaises(HostError) as refused:
            self.sessions.resume(sid)
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(len(self.launches(sid)), 1)
        holder.kill()
        holder.wait()
        self.sessions.resume(sid)  # closed there: a resume by hand brings it back
        self.assertEqual(len(self.launches(sid, 2)), 2)

    def late_holder(self, sid):
        """Charles opens the conversation in another program just after Relay's first look for one, which a pass
        over many chats lists the mini's programs for once (Sessions.one_listing): as a server bringing its own chats
        back can. The programs it started."""
        started, real = [], self.sessions.holder

        def holder(claude_id):
            found = real(claude_id)
            if claude_id == sid and not started:
                started.append(host_fakes.hold_conversation(self, sid))
            return found
        patch = mock.patch.object(self.sessions, "holder", side_effect=holder)
        patch.start()
        self.addCleanup(patch.stop)
        return started

    def test_a_start_looks_again_however_old_its_passs_listing(self):   # /simplify review, Minor 1
        sid = "6b2d4e81-late"
        self.remote_chat(sid, state="parked")
        with self.sessions.one_listing():
            self.assertIsNone(self.sessions.holder(sid))  # the pass's listing: nobody has it
            host_fakes.hold_conversation(self, sid)
            with self.assertRaises(HostError) as refused:
                self.sessions.resume_remote(sid, "a")
        self.assertEqual((str(refused.exception), refused.exception.status), (HELD, 409))
        time.sleep(0.5)  # a program started for it would have logged its launch by now
        self.assertEqual(self.launches(sid), [])

    def test_a_chat_coming_back_isnt_started_beside_a_program_that_took_it_up_since_relay_looked(self):   # Minor 1
        sid = "9a4c2e63-late"
        self.window_chat(sid)
        self.end_program(sid)  # it crashes
        started = self.late_holder(sid)
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.sessions.reap(), [sid])  # it rests instead of coming back
        self.assertEqual(len(started), 1)
        self.assertIn("couldn't bring 9a4c2e63-late back", logged.output[-1])
        time.sleep(0.5)  # a program started for it would have logged its launch by now
        self.assertEqual((len(self.launches(sid)), self.state(sid)), (1, "stopped"))
        self.assertEqual(self.host_notices()[-1], "Relay couldn't start gleam again. Try again on the mini with: "
                                                  "python3 -m Host resume 9a4c2e63")

    def test_a_move_doesnt_start_a_chat_beside_a_program_that_took_it_up_since_relay_looked(self):   # Minor 1
        sid = "2f8b6d14-late"
        self.window_chat(sid)
        started = self.late_holder(sid)
        result = Transfer(self.db, self.cfg, self.sessions, self.plans).relaunch(reason="settings")
        self.assertEqual(len(started), 1)
        self.assertEqual(result["failed"], [sid])
        time.sleep(0.5)  # a program started for it would have logged its launch by now
        self.assertEqual(len(self.launches(sid)), 1)
        self.assertEqual(self.db.get("transfers", result["id"])["data"]["sessions"][0]["failed"], HELD)

    def test_a_chat_held_elsewhere_mid_turn_gets_one_notice(self):
        sid = "7d2e8f10-held"
        self.window_chat(sid)
        host_fakes.set_mode(self.cfg, hold_turn=True)
        self.ask(sid, "Run the long migration")
        self.wait_state(sid, "running")
        host_fakes.set_mode(self.cfg)
        self.end_program(sid)  # it crashes mid-turn, and meanwhile Charles has it open in a terminal
        host_fakes.hold_conversation(self, sid)
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.reap(), [sid])
        self.assertEqual(self.state(sid), "stopped")
        notices = [(e["session"], e["data"]["text"]) for e in self.db.events_after(0, 10000) if e["type"] == "notice"]
        self.assertEqual(notices, [(None, "gleam: Run the long migration is open in another program on the mini, so "
                                          "Relay didn't start it again. Once it's closed there, bring it back with: "
                                          "python3 -m Host resume 7d2e8f10")])
        self.assertEqual(self.waiting(), [sid])

    def test_a_chat_held_elsewhere_with_a_continue_message_waiting_gets_one_notice(self):
        sid = "8c3f1a27-held"
        self.window_chat(sid)
        self.sessions.settle = 30.0  # a move's continue message is still waiting when its program ends
        self.sessions.queue_continue(sid, "p-continue")
        self.end_program(sid)  # and meanwhile Charles has the conversation open in a terminal
        host_fakes.hold_conversation(self, sid)
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.reap(), [sid])
        self.assertEqual(self.db.get("prompts", "p-continue")["status"], "failed")
        notices = [(e["session"], e["data"]["text"]) for e in self.db.events_after(0, 10000) if e["type"] == "notice"]
        self.assertEqual(notices, [(None, "gleam is open in another program on the mini, so Relay didn't start it "
                                          "again, and its cut-off turn won't carry on. Once it's closed there, bring "
                                          "it back with: python3 -m Host resume 8c3f1a27")])

    def test_a_chat_with_no_folder_says_relay_doesnt_know_it(self):
        self.remote_chat("nowhere", state="parked", cwd=None)
        with self.assertRaises(HostError) as refused:
            self.sessions.resume("nowhere")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         ("Relay doesn't know which folder this conversation is in.", 409))
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_a_resumed_chat_is_sent_a_prompt_only_once_remote_control_is_on_and_no_dialog_is_up(self):
        host_fakes.set_mode(self.cfg, rc_active_after=1.0, resume_dialog=True)
        self.remote_chat("moved", state="parked")
        self.sessions.resume("moved")
        self.sessions.queue_continue("moved", "p-continue")
        self.wait_state("moved", "idle")  # Claude Code runs SessionStart whether or not a dialog is up
        for _ in range(30):  # 1.5 seconds: Remote Control comes on after one, but the dialog stays
            self.pump()
            time.sleep(0.05)
        self.assertIn("/remote-control is active", self.tmux.capture("moved"))
        self.assertIn("Resume this conversation?", self.tmux.capture("moved", lines=0))
        self.assertEqual(self.db.get("prompts", "p-continue")["status"], "queued")  # Enter would answer it
        self.tmux.send_keys("moved", "Enter")  # Charles answers it, in python3 -m Host attach
        self.wait_prompt("p-continue", "delivered")
        self.assertEqual(self.prompts_to("moved"), [CONTINUE])

    def test_a_named_chat_takes_its_prompt_at_claudes_prompt(self):
        # Claude Code 2.1.332 draws a named conversation's name in its prompt box's top rule. A chat started from
        # Claude's apps, or with --name, keeps its name in its transcript, and a resumed one draws it again.
        self.remote_chat("named", state="parked")
        transcript = Path(self.db.get("sessions", "named")["transcript"])
        transcript.write_text(json.dumps({"type": "custom-title", "customTitle": "Relay probe",
                                          "sessionId": "named"}) + "\n")
        self.sessions.resume("named")
        self.sessions.queue_continue("named", "p-named")
        self.wait_state("named", "idle")
        host_fakes.wait_until(lambda: " Relay probe ─" in self.tmux.capture("named", lines=0))
        self.wait_prompt("p-named", "delivered")
        self.assertEqual(self.prompts_to("named"), [CONTINUE])

    def test_a_reply_that_quotes_a_question_doesnt_hold_a_prompt(self):
        # The chats in relay quote Claude Code's own words: only its prompt box says it's at its prompt.
        host_fakes.set_mode(self.cfg, say='The dialog reads "Resume this conversation?" after a long break.\r\n')
        self.remote_chat("relay-chat", state="parked")
        self.sessions.resume("relay-chat")
        self.sessions.queue_continue("relay-chat", "p-continue")
        self.wait_prompt("p-continue", "delivered")

    def held_continue(self, sid, **mode):
        """A chat window that came back for a cut-off turn, its continue message queued, and its screen as `mode`
        says. The prompts' states once it has been up longer than Relay holds a continue message."""
        host_fakes.set_mode(self.cfg, **mode)
        self.remote_chat(sid, state="parked")
        self.sessions.resume(sid)
        self.sessions.queue_continue(sid, f"p-{sid}")
        self.wait_state(sid, "idle")
        for _ in range(20):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.db.get("prompts", f"p-{sid}")["status"], "queued")  # Enter would answer what's up
        launched = self.db.get("sessions", sid)["launched"]
        self.db.upsert("sessions", {"id": sid, "launched": launched - DIALOG_HOLD - 1})  # up that long
        with self.assertLogs("relay.host", "WARNING"):
            for _ in range(5):
                self.pump()
                time.sleep(0.05)
        return self.prompt_states(f"p-{sid}")

    def test_a_question_holds_a_continue_message_only_so_long(self):
        self.assertEqual(self.held_continue("asked", resume_dialog=True), ["queued", "failed"])
        (notice,) = self.host_notices()
        self.assertEqual(notice, 'Relay didn\'t carry on the cut-off turn in gleam: Claude Code is asking "Resume '
                                 'this conversation?" in its window. See it with: python3 -m Host attach asked')
        self.assertEqual((host_fakes.calls(self.cfg, "dialog-answered"), self.prompts_to("asked")), ([], []))

    def test_a_notice_claude_code_closes_itself_is_closed_and_the_continue_message_goes(self):
        # 2.1.334 starts with one in the box's place for about 60 seconds: the continue message waits for the box.
        host_fakes.set_mode(self.cfg, closing_notice=True)
        self.remote_chat("noticed", state="parked")
        self.sessions.resume("noticed")
        self.sessions.queue_continue("noticed", "p-noticed")
        self.wait_state("noticed", "idle")
        with self.assertLogs("relay.host", "INFO") as logged:
            self.wait(lambda: self.prompts_to("noticed"), "the continue message never went")
        self.assertEqual(self.prompts_to("noticed"), [CONTINUE])
        self.assertEqual(len(host_fakes.calls(self.cfg, "notice-escape")), 1)
        self.assertEqual((host_fakes.calls(self.cfg, "notice-enter"), host_fakes.calls(self.cfg, "notice-input")),
                         ([], []))
        said = [line for line in logged.output if "closes itself" in line]
        self.assertEqual(len(said), 1, logged.output)
        self.assertIn("noticed", said[0])
        self.assertNotIn("Autocompact", "".join(logged.output))

    def test_a_notice_that_stays_is_closed_every_few_seconds_at_most_never_while_a_box_is_up(self):
        host_fakes.set_mode(self.cfg, closing_notice="stays")
        self.remote_chat("stuck", state="parked")
        self.sessions.resume("stuck")
        self.sessions.queue_continue("stuck", "p-stuck")
        self.wait_state("stuck", "idle")
        with mock.patch("Host.sessions.NOTICE_EVERY", 0.4):
            end = time.monotonic() + 1.3
            while time.monotonic() < end:
                self.pump()
                self.sessions.watch_remote()
                time.sleep(0.05)
        escapes = len(host_fakes.calls(self.cfg, "notice-escape"))
        self.assertTrue(2 <= escapes <= 4, escapes)  # about every 0.4 s, not every poll
        self.assertEqual((self.prompts_to("stuck"), host_fakes.calls(self.cfg, "notice-enter")), ([], []))
        # A window with its box up gets no Escape.
        host_fakes.set_mode(self.cfg)
        self.remote_chat("clear", state="parked")
        self.sessions.resume("clear")
        self.wait_state("clear", "idle")
        for _ in range(10):
            self.pump()
            self.sessions.watch_remote()
        self.assertEqual([c for c in host_fakes.calls(self.cfg, "escape") if c["env"]["RELAY_SESSION"] == "clear"], [])

    def test_a_notice_over_a_chat_with_remote_control_on_and_nothing_queued_is_closed(self):
        # A chat Charles uses from Claude's apps, brought back: nothing is queued, and watch_remote's no longer its.
        host_fakes.set_mode(self.cfg, closing_notice=True)
        self.remote_chat("quiet", state="parked")
        self.sessions.resume("quiet")
        self.wait_state("quiet", "idle")
        self.wait(lambda: (self.sessions.watch_remote(), self.db.get("sessions", "quiet")["rc_pending"])[1] is None,
                  "Remote Control never came on")
        self.assertEqual(host_fakes.calls(self.cfg, "notice-escape"), [])
        self.assertTrue(closing_notice(self.tmux.capture("quiet", lines=0)))
        with self.assertLogs("relay.host", "INFO"):
            self.assertEqual(self.sessions.close_notices(), ["quiet"])
        self.sessions._notice_pass = float("-inf")
        self.wait(lambda: prompt_up(self.tmux.capture("quiet", lines=0)), "its box never came back")
        self.assertEqual(len(host_fakes.calls(self.cfg, "notice-escape")), 1)
        self.sessions._notice_pass = float("-inf")
        self.assertEqual(self.sessions.close_notices(), [])  # a box up: nothing pressed
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_the_claude_in_chrome_question_over_a_chat_window_is_answered_escape_once(self):
        host_fakes.set_mode(self.cfg, chrome_dialog=True)
        self.remote_chat("browsing", state="parked")
        self.sessions.resume("browsing")
        self.wait_state("browsing", "idle")
        self.wait(lambda: (self.sessions.watch_remote(), self.db.get("sessions", "browsing")["rc_pending"])[1] is None,
                  "Remote Control never came on")
        self.assertTrue(chrome_asking(self.tmux.capture("browsing", lines=0)))
        with self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.sessions.close_notices(), ["browsing"])
        self.wait(lambda: prompt_up(self.tmux.capture("browsing", lines=0)), "its box never came back")
        self.assertEqual(len(host_fakes.calls(self.cfg, "chrome-escape")), 1)
        self.assertTrue(any("Claude in Chrome" in line for line in logged.output))
        self.sessions._notice_pass = float("-inf")
        self.assertEqual(self.sessions.close_notices(), [])
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_an_escape_a_dialog_wasnt_taking_yet_is_pressed_again_on_a_chat_window(self):
        host_fakes.set_mode(self.cfg, chrome_dialog=True, early_escape_lost=True)
        self.remote_chat("early", state="parked")
        self.sessions.resume("early")
        self.wait_state("early", "idle")
        with mock.patch("Host.sessions.NOTICE_EVERY", 0.6), mock.patch("Host.sessions.NOTICE_PASS", 0.0):
            self.wait(lambda: (self.sessions.close_notices(), prompt_up(self.tmux.capture("early", lines=0)))[1],
                      "its box never came back", timeout=20)
        self.assertGreaterEqual(len(host_fakes.calls(self.cfg, "escape-lost")), 1)
        self.assertEqual(len(host_fakes.calls(self.cfg, "chrome-escape")), 1)
        self.assertEqual(host_fakes.calls(self.cfg, "notice-enter"), [])

    def test_a_turn_under_way_is_never_sent_the_notices_escape(self):
        host_fakes.set_mode(self.cfg)
        self.remote_chat("busy", state="parked")
        self.sessions.resume("busy")
        self.wait_state("busy", "idle")
        row = self.db.get("sessions", "busy")
        screen = "Autocompact\n  Enter to confirm \u00b7 Esc to close\n"
        with mock.patch.object(self.tmux, "capture", return_value=screen), \
                mock.patch("Host.sessions.turn_under_way", return_value=True), \
                mock.patch.object(self.tmux, "send_keys") as sent:
            self.assertFalse(self.sessions._close_notice(row))
        sent.assert_not_called()

    def test_the_notice_pass_looks_only_at_windows_that_started_lately_and_only_every_few_seconds(self):
        host_fakes.set_mode(self.cfg)
        self.remote_chat("old", state="parked")
        self.sessions.resume("old")
        self.wait_state("old", "idle")
        launched = self.db.get("sessions", "old")["launched"]
        self.db.upsert("sessions", {"id": "old", "launched": launched - NOTICE_WINDOW - 1})
        with mock.patch.object(self.tmux, "capture", wraps=self.tmux.capture) as captured:
            self.sessions._notice_pass = float("-inf")
            self.assertEqual(self.sessions.close_notices(), [])
            captured.assert_not_called()  # started long ago: not captured at all
            self.db.upsert("sessions", {"id": "old", "launched": time.time()})
            self.sessions._notice_pass = float("-inf")
            self.sessions.close_notices()
            self.assertEqual(captured.call_count, 1)
            self.sessions._notice_pass = time.monotonic() - 0.5  # the last pass was half a second ago
            self.sessions.close_notices()
            self.assertEqual(captured.call_count, 1)  # no second look

    def test_a_window_that_is_gone_is_forgotten_by_the_notice_pass(self):
        self.sessions._noticed["gone"] = 1.0
        self.sessions.close_notices()
        self.assertNotIn("gone", self.sessions._noticed)

    def test_a_window_not_at_claudes_prompt_holds_a_continue_message_only_so_long(self):
        self.assertEqual(self.held_continue("lost", no_prompt_box=True), ["queued", "failed"])
        (notice,) = self.host_notices()
        self.assertEqual(notice, "Relay didn't carry on the cut-off turn in gleam: its window isn't at Claude's "
                                 "prompt. See it with: python3 -m Host attach lost")
        self.assertEqual(self.prompts_to("lost"), [])

    def test_a_chat_window_asked_to_enable_remote_control_is_answered_once_each_start(self):   # E3 (hunt 2B I4)
        host_fakes.set_mode(self.cfg, chat_asks_enable="always")  # it asks at every start
        self.remote_chat("asked", state="parked")
        for start in (1, 2):
            with self.subTest(start=start):
                self.sessions.resume("asked")
                self.wait(lambda: (self.sessions.watch_remote(), self.db.get("sessions", "asked")["rc_pending"])[1]
                          is None, "Remote Control never came on")
                for _ in range(5):
                    self.sessions.watch_remote()
                self.assertEqual([c["answer"] for c in host_fakes.calls(self.cfg, "enable-answered")], ["y"] * start)
                self.assertTrue(self.sessions.stop("asked"))

    def test_a_chat_brought_back_before_the_network_is_up_waits_for_it(self):   # E5 (hunt 2A §6)
        host_fakes.set_mode(self.cfg, rc_inactive=True)  # its Remote Control hasn't come on
        self.remote_chat("early", state="parked")
        self.sessions.resume("early")
        self.wait_state("early", "idle")
        launched = self.db.get("sessions", "early")["rc_pending"]
        # Nothing of Relay's has reached Claude's service yet, as when the router is still starting after a power
        # cut: however long that takes, the chat isn't stopped.
        self.assertEqual(self.sessions.watch_remote(now=launched + 10 * RC_WAIT, reached=None), [])
        # Once a server reaches the service, the chat has its whole wait from then.
        up = launched + 10 * RC_WAIT
        self.assertEqual(self.sessions.watch_remote(now=up + RC_WAIT - 1, reached=up), [])
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.watch_remote(now=up + RC_WAIT + 1, reached=up), ["early"])

    def test_a_chat_window_without_remote_control_is_stopped_with_a_reason(self):
        host_fakes.set_mode(self.cfg, rc_inactive=True)
        self.remote_chat("unseen", state="parked")
        self.sessions.resume("unseen")
        self.sessions.queue_continue("unseen", "p-continue")
        self.wait_state("unseen", "idle")
        launched = self.db.get("sessions", "unseen")["rc_pending"]
        self.assertEqual(self.sessions.watch_remote(now=launched + RC_WAIT - 1), [])  # it has a while to come on
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.db.get("prompts", "p-continue")["status"], "queued")  # nothing goes to a chat no app sees
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.watch_remote(now=launched + RC_WAIT + 1), ["unseen"])
        self.assertEqual((self.state("unseen"), self.tmux.window("unseen")), ("stopped", None))
        self.assertEqual(self.host_notices(), [
            "Remote Control didn't start for gleam, so Relay stopped it there, and its cut-off turn won't carry on. "
            "Claude Code said: Remote Control not started here · another Claude Code on this machine already has "
            "Remote Control for this conversation. Try again on the mini with: python3 -m Host resume unseen"])
        # Its continue message belonged to the program that's gone: it fails, and nothing pastes it later.
        self.assertEqual(self.db.get("prompts", "p-continue")["status"], "failed")
        self.assertEqual(self.prompt_states("p-continue"), ["queued", "failed"])
        self.assertEqual(self.waiting(), ["unseen"])
        host_fakes.set_mode(self.cfg)
        self.sessions.resume("unseen")  # with Remote Control on, a resume by hand brings it back
        self.assertEqual(self.waiting(), [])  # and it no longer waits for Charles
        self.wait_state("unseen", "idle")
        for _ in range(20):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts_to("unseen"), [])
        self.assertEqual(self.sessions.watch_remote(), [])
        self.assertIsNone(self.db.get("sessions", "unseen")["rc_pending"])

    def test_remote_control_is_known_from_the_transcript_once_its_line_has_left_the_screen(self):
        host_fakes.set_mode(self.cfg, rc_then_lines=80)  # a turn's output, say, before Relay looks
        self.remote_chat("busy", state="parked")
        self.sessions.resume("busy")
        self.wait_state("busy", "idle")
        host_fakes.wait_until(lambda: "line 80" in self.tmux.capture("busy"))
        self.assertNotIn("/remote-control is active", self.tmux.capture("busy"))  # a screen that keeps no history
        launched = self.db.get("sessions", "busy")["rc_pending"]
        self.assertEqual(self.sessions.watch_remote(now=launched + RC_WAIT + 1), [])  # never stopped while working
        self.assertIsNone(self.db.get("sessions", "busy")["rc_pending"])
        self.assertTrue(self.tmux.alive("busy"))

    def test_remote_control_recorded_by_an_earlier_run_doesnt_count(self):
        self.remote_chat("again", state="parked")
        transcript = self.db.get("sessions", "again")["transcript"]
        earlier = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 3600))
        with open(transcript, "a") as stream:  # a resumed transcript keeps every run's record
            stream.write(json.dumps({"type": "system", "subtype": "bridge_status", "timestamp": earlier,
                                     "content": "/remote-control is active · Continue here"}) + "\n")
        host_fakes.set_mode(self.cfg, rc_said="Couldn't reconnect to your Remote Control session")
        self.sessions.resume("again")
        self.wait_state("again", "idle")
        launched = self.db.get("sessions", "again")["rc_pending"]
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.watch_remote(now=launched + RC_WAIT + 1), ["again"])
        self.assertEqual(self.host_notices(), [
            "Remote Control didn't start for gleam, so Relay stopped it there. Claude Code said: Couldn't reconnect to "
            "your Remote Control session. Try again on the mini with: python3 -m Host resume again"])

    def prompt_states(self, prompt_id):
        return [e["data"]["status"] for e in self.db.events_after(0, 10000)
                if e["type"] == "prompt.status" and e["data"]["id"] == prompt_id]

    def test_a_continue_message_goes_only_to_the_program_it_was_queued_for(self):
        for sid in ("moved", "aged"):
            self.window_chat(sid)
        self.last_active("aged", 4 * 86400)
        for sid in ("moved", "aged"):  # nothing delivers in between: each program ends before its message is pasted
            self.sessions.queue_continue(sid, f"p-{sid}")  # as a move does, for the program it started
            self.end_program(sid)
        self.assertEqual(self.sessions.reap(), ["aged"])  # one comes back, the other rests
        self.launches("moved", 2)
        self.wait_state("moved", "idle")
        for _ in range(20):
            self.pump()
            time.sleep(0.05)
        for sid in ("moved", "aged"):
            with self.subTest(sid=sid):
                self.assertEqual(self.prompt_states(f"p-{sid}"), ["queued", "failed"])
                self.assertEqual(self.prompts_to(sid), [])  # never pasted into the program that came after
        # Each cut-off turn that didn't carry on is told, the one back in a window and the one at rest alike.
        self.assertEqual(self.host_notices(), 2 * [
            "Claude's reply in gleam was cut off and didn't carry on: Claude Code ended there again before Relay "
            "could continue it. Ask Claude to continue if you still want it."])

    def test_a_continue_message_from_before_the_window_started_is_never_pasted(self):
        self.window_chat("restarted")
        launched = self.db.get("sessions", "restarted")["launched"]
        # Left queued by a restart's program before this one, as a host that died before it could fail it would.
        self.db.upsert("transfers", {"id": "tr_restart", "target": "a", "phase": "done", "started": launched - 20,
                                     "finished": launched - 5, "data": {"relaunch": True, "sessions": []}})
        old = continue_id("tr_restart", "restarted")
        self.db.upsert("prompts", {"id": old, "session": "restarted", "text": CONTINUE, "status": "queued",
                                   "created": launched - 10, "sent": None, "delivered": None})
        with self.assertLogs("relay.host", "WARNING") as logged:
            for _ in range(20):
                self.pump()
                time.sleep(0.05)
        self.assertIn("queued for an earlier program", logged.output[0])
        self.assertEqual((self.db.get("prompts", old)["status"], self.prompts_to("restarted")), ("failed", []))
        # Its turn doesn't carry on, and Charles is told why (Ruling 18).
        self.assertEqual(self.host_notices(), [
            "Claude's reply in gleam was cut off by the restart and didn't carry on: Claude Code ended there before "
            "Relay could continue it. Ask Claude to continue if you still want it."])

    def test_a_continue_message_for_a_session_no_longer_stored_is_told_by_its_id(self):
        self.db.upsert("prompts", {"id": "p-gone", "session": "gone", "text": CONTINUE, "status": "queued",
                                   "created": time.time(), "sent": None, "delivered": None})
        self.sessions.settle_sent("gone")  # its program is gone, and so is its row
        self.assertEqual(self.db.get("prompts", "p-gone")["status"], "failed")
        self.assertEqual(self.host_notices(), [
            "Claude's reply in gone was cut off and didn't carry on: Claude Code ended there again before Relay could "
            "continue it. Ask Claude to continue if you still want it."])

    def test_a_turn_brought_back_that_ends_again_before_it_carries_on_is_told(self):   # Ruling 18
        self.window_chat("flaky")
        host_fakes.set_mode(self.cfg, hold_turn=True)
        self.ask("flaky", "Run the long migration")
        self.wait_state("flaky", "running")
        host_fakes.set_mode(self.cfg)
        self.end_program("flaky")
        self.sessions.settle = 30.0  # it comes back, and ends again before its continue message is pasted
        self.assertEqual(self.sessions.reap(), [])
        self.wait_state("flaky", "idle")
        self.end_program("flaky")
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.reap(), ["flaky"])  # within minutes of coming back: it waits, at rest
        self.assertEqual([(p["text"], p["status"]) for p in self.db.rows("prompts", order="created")],
                         [(CONTINUE, "failed")])
        self.assertEqual(self.host_notices(), [
            "Claude's reply in gleam: Run the long migration was cut off and didn't carry on: Claude Code ended there "
            "again before Relay could continue it. Ask Claude to continue if you still want it."])

    def test_a_continue_message_fails_once_charles_sends_a_prompt_of_his_own(self):   # Ruling 19
        self.sessions.settle = 30.0  # each window has only just gone idle, so nothing is pasted yet
        for sid in ("hooked", "written"):
            self.window_chat(sid)
            self.sessions.queue_continue(sid, f"p-{sid}")  # a cut-off turn about to carry on
        # Charles types in one from his phone, and its hook says so.
        host_fakes.spool_hook(self.cfg, "hooked", "UserPromptSubmit", prompt="Never mind, fix the signup screen")
        self.ingest.poll()
        self.assertEqual(self.prompt_states("p-hooked"), ["queued", "failed"])
        # In the other, his prompt is in the transcript before its hook has come.
        host_fakes.begin_turn(Path(self.db.get("sessions", "written")["transcript"]),
                              "Never mind, fix the signup screen", replied=False)
        self.sessions.deliver()
        self.assertEqual(self.prompt_states("p-written"), ["queued", "failed"])
        self.sessions.settle = 0.2
        for _ in range(20):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts_to("hooked"), self.prompts_to("written")), ([], []))

    def test_a_continue_message_fails_when_its_window_shows_a_turn_running(self):   # Ruling 19
        # A turn runs there before Relay pastes it, which no cut turn is: one Charles began a moment ago, whose hook
        # and transcript line Relay hasn't read yet, or one Claude Code began itself. This one is Claude Code's.
        host_fakes.set_mode(self.cfg, turn_on_start=True)
        self.remote_chat("busy", state="parked")
        self.sessions.resume("busy")
        self.sessions.queue_continue("busy", "p-continue")
        self.wait_state("busy", "idle")  # its hooks say idle
        host_fakes.wait_until(lambda: "esc to interrupt" in self.tmux.capture("busy", lines=0))
        self.wait(lambda: self.db.get("prompts", "p-continue")["status"] == "failed",
                  "the continue message never failed")
        self.assertEqual((self.prompt_states("p-continue"), self.prompts_to("busy")), (["queued", "failed"], []))

    def test_relays_own_continue_message_isnt_charles_moving_on(self):   # Ruling 19
        self.window_chat("continuing")
        self.sessions.queue_continue("continuing", "p-first")
        host_fakes.wait_until(lambda: (self.sessions.deliver(), self.db.get("prompts", "p-first")["status"])[1]
                              == "sent", message="the continue message was never pasted")
        self.sessions.queue_continue("continuing", "p-second")  # queued before the first one's hook is read
        host_fakes.wait_until(lambda: (self.ingest.poll(), self.db.get("prompts", "p-first")["status"])[1]
                              == "delivered", message="the continue message's hook never came")
        self.assertEqual(self.db.get("prompts", "p-second")["status"], "queued")
        # Nor does the transcript, which holds the first, count it as his.
        self.wait_prompt("p-second", "delivered")
        self.assertEqual(self.prompts_to("continuing"), [CONTINUE, CONTINUE])

    def test_the_message_about_stopped_background_work_is_relays_own_too(self):   # 2026-12-09
        # Startup keeps one still waiting, Charles's own prompt fails it, and Relay's paste of it isn't his.
        self.sessions.settle = 30.0  # each window has only just gone idle, so nothing is pasted yet
        for sid in ("hooked", "written", "waiting"):
            self.window_chat(sid)
            self.sessions.queue_continue(sid, f"p-{sid}", CONTINUE_BACKGROUND)
        self.assertEqual(self.sessions.fail_leftovers(), [])
        host_fakes.spool_hook(self.cfg, "hooked", "UserPromptSubmit", prompt="Never mind, fix the signup screen")
        self.ingest.poll()
        host_fakes.begin_turn(Path(self.db.get("sessions", "written")["transcript"]),
                              "Never mind, fix the signup screen", replied=False)
        self.sessions.settle = 0.2
        host_fakes.wait_until(lambda: (self.sessions.deliver(), self.db.get("prompts", "p-waiting")["status"])[1]
                              == "sent", message="the message was never pasted")
        self.assertEqual([self.prompt_states(p)[-1] for p in ("p-hooked", "p-written")], ["failed", "failed"])
        self.sessions.queue_continue("waiting", "p-second", CONTINUE_BACKGROUND)
        host_fakes.wait_until(lambda: (self.ingest.poll(), self.db.get("prompts", "p-waiting")["status"])[1]
                              == "delivered", message="the message's hook never came")
        self.assertEqual(self.db.get("prompts", "p-second")["status"], "queued")
        self.wait_prompt("p-second", "delivered")
        self.assertEqual(self.prompts_to("waiting"), [CONTINUE_BACKGROUND, CONTINUE_BACKGROUND])

    def test_revive_brings_back_only_chats_still_open(self):   # Review Focus 5
        pids = {sid: self.window_chat(sid) for sid in ("fresh", "quiet", "aged", "kept", "ended")}
        for sid, hours in (("fresh", 2), ("quiet", 48), ("aged", 96), ("kept", 2)):
            self.last_active(sid, hours * 3600)
        self.assertTrue(self.sessions.stop("ended"))  # ended a minute before the restart, as /exit does
        # The host restarts: three windows went with it, and one outlived it.
        for sid in ("fresh", "quiet", "aged", "ended"):
            self.tmux.kill_window(sid)
        host_fakes.wait_until(lambda: not any(alive(pids[sid]) for sid in ("fresh", "quiet", "aged")))
        # The one quiet for two days comes back too: a chat window stays open for three.
        self.assertEqual(self.sessions.revive(), ["fresh", "quiet"])
        first, second = self.launches("fresh", 2)
        self.assertEqual(second["argv"], ["--resume", "fresh", "--remote-control", "--permission-mode",
                                          "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        # Not the model its SessionStart reported: a resumed conversation keeps the one Claude Code saved with it.
        self.assertEqual(second["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        self.wait_state("fresh", "idle")
        self.assertEqual(self.db.get("sessions", "fresh")["remote"], "window")
        # The one from four days ago stays on disk, parked; the one that outlived the host runs on.
        self.assertEqual(self.state("aged"), "parked")
        self.assertEqual(self.sessions.reap(), [])
        self.assertEqual([len(self.launches(sid)) for sid in ("aged", "kept", "ended")], [1, 1, 1])
        self.assertEqual(self.state("ended"), "parked")
        self.assertTrue(alive(pids["kept"]))
        self.assertEqual(self.sessions.revive(), [])

    def titled_launch(self, sid, custom=None, **fields):
        """The arguments a chat is brought back with, once resumed with these fields, and its custom-title.json."""
        self.remote_chat(sid, state="parked", **fields)
        if custom is not None:
            folder = Path(self.db.get("sessions", sid)["transcript"]).with_suffix("")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "custom-title.json").write_text(json.dumps({"customTitle": custom}))
        self.sessions.resume(sid)
        return self.launches(sid, 1)[0]["argv"]

    def test_a_chat_comes_back_named_by_its_own_title_in_claudes_apps(self):
        argv = self.titled_launch("t-custom", custom="Reel plans batch handoff", title="first prompt of the chat")
        self.assertEqual(argv[:6], ["--resume", "t-custom", "--remote-control", "Reel plans batch handoff", "--name",
                                    "Reel plans batch handoff"])

    def test_a_chat_with_no_title_of_its_own_comes_back_named_by_its_first_prompt_cut_at_a_word(self):
        argv = self.titled_launch("t-prompt", title="  Fix the   login page\nso it works  ")
        self.assertEqual(argv[2:6], ["--remote-control", "Fix the login page so it works", "--name",
                                     "Fix the login page so it works"])
        long = " ".join(["word"] * 30)  # 149 characters
        argv = self.titled_launch("t-long", title=long)
        name = argv[argv.index("--name") + 1]
        self.assertEqual(name, " ".join(["word"] * 12) + "\u2026")  # 59 + the ellipsis is 60; a 13th word would pass it
        self.assertLessEqual(len(name), 60)
        self.assertEqual(argv[3], name)
        argv = self.titled_launch("t-unbroken", title="x" * 100)
        self.assertEqual(argv[3], "x" * 59 + "\u2026")

    def test_a_stored_title_that_starts_with_a_file_mention_comes_back_without_it(self):
        up = "/Users/studiomini/Library/Application Support/Claude Relay/profiles/b/uploads/b92990ec-adb2"
        argv = self.titled_launch("t-mention", title=f'@"{up}/4c888deb-Pathlete_Bryce.docx" I sent this to Tyler. Help me plan')
        self.assertEqual(argv[2:6], ["--remote-control", "I sent this to Tyler. Help me plan", "--name",
                                     "I sent this to Tyler. Help me plan"])
        argv = self.titled_launch("t-only", title=f'@"{up}/4c888deb-Pathlete_Bryce.docx"')
        self.assertEqual(argv[3], "Pathlete_Bryce.docx")
        # A title stored before this change, cut off inside the quotes, has no name; Claude names the chat itself.
        argv = self.titled_launch("t-cut", title='@"/Users/studiomini/Library/Application Support/Claude Rela\u2026')
        self.assertEqual(argv[:3], ["--resume", "t-cut", "--remote-control"])
        self.assertEqual(argv[3], "--permission-mode")
        self.assertEqual(chat_name({"title": "mail a@b.com"}), "mail a@b.com")

    def test_a_chat_with_no_title_at_all_comes_back_unnamed(self):
        argv = self.titled_launch("t-none")
        self.assertEqual(argv, ["--resume", "t-none", "--remote-control", "--permission-mode", "bypassPermissions",
                                "--settings", str(self.cfg.rc_settings)])

    def test_a_title_with_quotes_spaces_or_a_leading_dash_arrives_as_one_argument_no_flag_can_be_read_from(self):
        tricky = 'say "hi" and \'bye\''
        argv = self.titled_launch("t-quotes", custom=tricky)
        self.assertEqual(argv[3], tricky)
        self.assertEqual(argv[5], tricky)
        argv = self.titled_launch("t-dash", custom="--dangerously-skip-permissions now")
        self.assertEqual(argv[2], "--remote-control=--dangerously-skip-permissions now")  # one argument: no value to read
        self.assertEqual(argv[3:5], ["--name", "--dangerously-skip-permissions now"])
        self.assertEqual(argv[5], "--permission-mode")

    def test_revive_brings_back_a_servers_chats_once_that_server_has_ended(self):
        # A server's chats are known only by their hooks, and a server that ended (with the mini, or on its own) sent
        # none for them. A server started again brings back its recent chats itself, and each reports starting:
        # revive is told, for each folder due, when the server now running there started.
        nested = self.project / "app"  # served on its own, inside the project
        other = self.cfg.test_tmp / "projects" / "relay"
        worktree = self.project / ".claude" / "worktrees" / "feature"
        for folder in (nested, other, worktree):
            folder.mkdir(parents=True)
        for folder in (self.project, nested, other):
            Folders(self.db, self.cfg).add(str(folder))
        self.remote_chat("chosen", age=2 * 3600, model="claude-opus-5-5", effort="high")
        self.remote_chat("busy", state="running", age=3600, cwd=str(worktree))
        host_fakes.begin_turn(Path(self.db.get("sessions", "busy")["transcript"]), "Fix the coupon bug")
        self.remote_chat("asked", state="running", age=3600, title="Fix the login screen")  # not yet answered
        host_fakes.begin_turn(Path(self.db.get("sessions", "asked")["transcript"]), "Fix the login screen",
                              replied=False)
        self.remote_chat("old", age=4 * 86400)
        self.remote_chat("restored", age=3600)
        self.remote_chat("in-app", age=3600, cwd=str(nested))
        start = time.time()  # when the project's server started again
        self.db.upsert("sessions", {"id": "restored", "last_start": start + 1})  # its server brought it back
        self.assertEqual(self.sessions.revive(), [])  # at startup a server's chats wait for their server
        self.assertEqual(self.sessions.revive(servers={str(other): start}), [])  # another folder's server
        self.assertEqual(self.sessions.revive(servers={str(self.project): start - 5 * 86400}), [])  # ran them all
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])
        self.assertEqual(sorted(self.sessions.revive(servers={str(self.project): start})), ["asked", "busy", "chosen"])
        # The one its server brought back runs on there, and so does the one in a folder served on its own.
        for sid in ("restored", "in-app"):
            with self.subTest(sid=sid):
                self.assertEqual((self.state(sid), self.launches(sid)), ("idle", []))
        # Each carries on in a window of its own, with the effort it ran with, and on the model Claude Code saved with
        # it, which a resumed conversation keeps unless --model says otherwise.
        (chosen,) = self.launches("chosen", 1)
        self.assertEqual(chosen["argv"], ["--resume", "chosen", "--remote-control", "--permission-mode",
                                          "bypassPermissions", "--settings", str(self.cfg.rc_settings),
                                          "--effort", "high"])
        (busy,) = self.launches("busy", 1)
        self.assertEqual(Path(busy["cwd"]).resolve(), worktree.resolve())
        # The one cut off while Claude was answering carries on, as after a move, and the others are sent nothing:
        # one whose prompt Claude hadn't begun to answer may have been stopped from the phone (Ruling 21).
        self.wait(lambda: self.prompts_to("busy") == [CONTINUE], "the continue message never arrived")
        self.wait(lambda: {self.state(sid) for sid in ("chosen", "busy", "asked")} == {"idle"},
                  "the chats never came back")
        self.assertEqual((self.prompts_to("chosen"), self.prompts_to("asked")), ([], []))
        self.assertEqual([p["session"] for p in self.db.rows("prompts")], ["busy"])
        self.assertEqual(self.host_notices(), [
            "gleam: Fix the login screen ended before Claude answered its last prompt, so Relay didn't send it on "
            "when it came back. Send it again if you still want it."])
        # The old one ended with its server: it stays on disk, and Resume brings it back by hand.
        self.assertEqual(self.state("old"), "parked")
        self.assertEqual(self.launches("old"), [])
        self.sessions.resume("old")
        self.assertEqual(self.launches("old", 1)[0]["argv"][:3], ["--resume", "old", "--remote-control"])

    def test_only_a_usage_limit_carries_a_failed_turn_on_when_its_chat_comes_back(self):   # Ruling 28
        Folders(self.db, self.cfg).add(str(self.project))
        failed = (("limited", False, "rate_limit", "You've hit your 5-hour limit · resets 2:30pm"),
                  ("dropped", True, "server_error", "API Error: Connection refused"),
                  ("blocked", False, "invalid_request", "API Error: Request blocked before it reached the API"))
        for sid, replied, kind, text in failed:  # each turn ended in an API error before its server ended
            self.remote_chat(sid, state="error", age=600, title="Run the migration")
            transcript = Path(self.db.get("sessions", sid)["transcript"])
            host_fakes.begin_turn(transcript, "Run the migration", replied=replied)
            host_fakes.fail_turn(transcript, kind, text)
        self.assertEqual(sorted(self.sessions.revive(servers={str(self.project): None})),
                         ["blocked", "dropped", "limited"])
        self.wait(lambda: self.prompts_to("limited") == [CONTINUE], "the limited turn never carried on")
        self.wait(lambda: {self.state(sid) for sid in ("dropped", "blocked")} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts_to("dropped"), self.prompts_to("blocked")), ([], []))
        self.assertEqual(self.host_notices(), [])

    @staticmethod
    def resets_at(at, limit="5-hour limit"):
        """What Claude Code 2.1.337 shows when a usage limit stops a turn, for one that resets at `at`, in UTC."""
        when = datetime.fromtimestamp(at, timezone.utc)
        shown = f"{when.hour % 12 or 12}" + (f":{when.minute:02d}" if when.minute else "") + \
            ("am" if when.hour < 12 else "pm")
        day = f"{when:%b} {when.day} at " if at - time.time() > 86400 else ""
        return f"You've hit your {limit} · resets {day}{shown} (UTC)"

    def limited(self, sid, said):
        """The usage limit stops the chat's turn, showing `said`, as Claude Code 2.1.337 records it in the transcript
        and its StopFailure hook reports it. The record's uuid."""
        transcript = Path(self.db.get("sessions", sid)["transcript"])
        host_fakes.begin_turn(transcript, "Find more to clean up")
        stop = host_fakes.fail_turn(transcript, "rate_limit", said)
        host_fakes.spool_hook(self.cfg, sid, "StopFailure", error="rate_limit", last_assistant_message=said)
        self.wait_state(sid, "error")
        return stop

    def test_a_chat_window_the_usage_limit_stopped_carries_on_once_the_limit_has_reset(self):
        host_fakes.set_mode(self.cfg, suggest="commit the follow-up files")  # Claude Code's, dim: nothing typed
        self.window_chat("limited")
        before = self.db.get("sessions", "limited")["last_activity"]
        resets = (int(time.time()) // 60 + 120) * 60
        prompt = limit_continue_id("limited", self.limited("limited", self.resets_at(resets)))
        # Not until the limit has reset and Claude Code's own continue has had its time, nor while a move runs.
        self.assertEqual(self.sessions.continue_after_limits(now=resets + LIMIT_GRACE - 1), [])
        self.db.upsert("transfers", {"id": "tr_open", "target": "a", "phase": "stopping", "started": time.time()})
        self.assertEqual(self.sessions.continue_after_limits(now=resets + LIMIT_GRACE), [])
        self.db.upsert("transfers", {"id": "tr_open", "finished": time.time()})
        # Then Relay's continue message goes, once.
        with self.assertLogs("relay.host", "INFO") as logged:
            self.assertEqual(self.sessions.continue_after_limits(now=resets + LIMIT_GRACE), [prompt])
        self.assertEqual(self.sessions.continue_after_limits(now=resets + LIMIT_GRACE), [])
        self.wait_prompt(prompt, "delivered")
        self.wait_state("limited", "idle")
        self.assertEqual(self.prompts_to("limited"), [CONTINUE])
        self.assertIn("limited's usage limit has reset", "\n".join(logged.output))
        # It's Relay's turn, not Charles's: his last activity in the chat stays where it was.
        self.assertEqual(self.db.get("sessions", "limited")["last_activity"], before)
        self.assertEqual(self.host_notices(), [])

    def test_a_usage_limit_stop_is_left_alone_once_carried_on_or_without_a_reset_in_reach(self):
        resets = (int(time.time()) // 60 + 120) * 60
        # Claude Code's own continue carried it on, or Charles did: its transcript no longer ends in the stop, though
        # its state may not say so yet.
        self.window_chat("carried")
        self.limited("carried", self.resets_at(resets))
        own = ("I hit my usage limit while you were working, but it has reset now. Please continue from where you "
               "left off.")
        self.ask("carried", own)
        self.wait(lambda: self.state("carried") == "idle", "Claude Code's own continue never ran")
        self.db.upsert("sessions", {"id": "carried", "state": "error"})
        # A week's limit, further out than Relay waits.
        self.window_chat("weekly")
        self.limited("weekly", self.resets_at(resets + 3 * 86400, "weekly limit"))
        # A spend limit, which names no reset; and a chat its folder's server runs, with no window of Relay's to type
        # into.
        for sid, said, remote in (("spent", "You've hit your monthly spend limit · raise it at "
                                            "claude.ai/settings/usage?from=cc_cli_limit_message", "window"),
                                  ("served", self.resets_at(resets), "server")):
            self.remote_chat(sid, state="error", remote=remote)
            transcript = Path(self.db.get("sessions", sid)["transcript"])
            host_fakes.begin_turn(transcript, "Find more to clean up")
            host_fakes.fail_turn(transcript, "rate_limit", said)
        for now in (resets + LIMIT_GRACE, resets + 3 * 86400 + LIMIT_GRACE):
            self.assertEqual(self.sessions.continue_after_limits(now=now), [])
        self.assertEqual((self.prompts_to("carried"), self.prompts_to("weekly"), self.db.rows("prompts")),
                         ([own], [], []))

    def test_a_window_not_at_claudes_prompt_or_with_a_draft_in_its_box_isnt_typed_into(self):
        resets = (int(time.time()) // 60 + 120) * 60
        host_fakes.set_mode(self.cfg, no_prompt_box=True)  # something Relay doesn't know stands in the box's place
        self.window_chat("boxless")
        self.limited("boxless", self.resets_at(resets))
        host_fakes.set_mode(self.cfg, draw_drafts=True)
        self.window_chat("drafted")
        self.limited("drafted", self.resets_at(resets))
        self.tmux.paste("drafted", "half a thought")  # typed on the mini's own screen, not sent
        host_fakes.wait_until(lambda: "❯ half a thought" in self.tmux.capture("drafted", lines=0))
        for _ in range(3):  # each pass looks again, and leaves them, and tells Charles nothing
            self.assertEqual(self.sessions.continue_after_limits(now=resets + LIMIT_GRACE), [])
        self.assertEqual((self.prompts_to("boxless"), self.prompts_to("drafted")), ([], []))
        self.assertEqual((self.db.rows("prompts"), self.host_notices()), ([], []))

    def test_a_chat_whose_folder_has_a_hash_in_its_name_starts_in_that_folder(self):
        # tmux reads #S in a start folder as its session's name, and starts in the home folder when that isn't there.
        folder = self.cfg.test_tmp / "projects" / "F#Scripts"
        folder.mkdir()
        self.remote_chat("hashed", state="parked", cwd=str(folder))
        self.sessions.resume("hashed")
        (launch,) = self.launches("hashed", 1)
        self.assertEqual(Path(launch["cwd"]).resolve(), folder.resolve())
        self.wait_state("hashed", "idle")

    def test_a_chat_whose_folder_is_gone_is_never_started_elsewhere(self):
        Folders(self.db, self.cfg).add(str(self.project))
        worktree = self.project / ".claude" / "worktrees" / "brave"  # a server's worktree, cleaned up when it stopped
        self.remote_chat("gone", state="parked", cwd=str(worktree))
        with self.assertRaises(HostError) as refused:
            self.sessions.resume("gone")
        self.assertEqual(refused.exception.status, 409)
        self.assertIn(str(worktree), str(refused.exception))
        self.remote_chat("crashed", cwd=str(worktree))  # live, its program gone: it rests instead of coming back
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.revive(servers={str(self.project): None}), [])
        self.assertEqual(self.state("crashed"), "stopped")
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])  # tmux would have started it in the home folder

    def test_a_servers_chats_rest_once_their_folder_isnt_served(self):
        Folders(self.db, self.cfg).add(str(self.project))
        removed = self.cfg.test_tmp / "projects" / "humanpost"
        removed.mkdir()
        self.remote_chat("served", age=600)
        self.remote_chat("left", state="running", age=600, cwd=str(removed))  # its folder was removed
        self.assertEqual(self.sessions.revive(), [])
        self.assertEqual((self.state("served"), self.state("left")), ("idle", "stopped"))
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])
        self.sessions.resume("left")  # by hand, as python3 -m Host resume does
        self.assertEqual(self.launches("left", 1)[0]["argv"][:3], ["--resume", "left", "--remote-control"])
        # A folder where no server runs at all: every chat it had has ended.
        self.assertEqual(self.sessions.revive(servers={str(self.project): None}), ["served"])

    def test_a_chat_window_whose_program_dies_comes_back(self):
        pids = {sid: self.window_chat(sid) for sid in ("calm", "busy", "continuing", "exited", "aged")}
        host_fakes.set_mode(self.cfg, hold_turn=True)
        self.ask("busy", "Fix the coupon bug")
        self.wait_state("busy", "running")
        host_fakes.set_mode(self.cfg)
        # A continue message pasted just before the crash, after a move, which never reached Claude Code: it belonged
        # to the program that ended, so it fails, and no turn of its own began.
        self.db.upsert("prompts", {"id": "p-moved", "session": "continuing", "text": CONTINUE, "status": "sent",
                                   "created": time.time(), "sent": time.time(), "delivered": None})
        self.last_active("aged", 4 * 86400)
        # /exit from the phone: Claude Code runs SessionEnd before its program goes, and the reaper reads it first.
        host_fakes.spool_hook(self.cfg, "exited", "SessionEnd", reason="prompt_input_exit")
        for sid in pids:
            self.end_program(sid)
        self.assertEqual(self.sessions.reap(), ["aged"])
        # The three that crashed come back in Remote Control under the current plan.
        for sid in ("calm", "busy", "continuing"):
            with self.subTest(sid=sid):
                launch = self.launches(sid, 2)[-1]
                self.assertEqual(launch["argv"][:3], ["--resume", sid, "--remote-control"])
                self.assertEqual(launch["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        # A turn that was cut off while Claude was answering carries on, and nothing else does.
        self.wait(lambda: self.prompts_to("busy") == ["Fix the coupon bug", CONTINUE], "the cut-off turn never carried on")
        self.wait(lambda: {self.state(sid) for sid in ("calm", "continuing")} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts_to("continuing"), self.prompts_to("calm")), ([], []))
        continuing = self.db.rows("prompts", "session = 'continuing'", order="created")
        self.assertEqual([(p["id"], p["status"]) for p in continuing], [("p-moved", "failed")])
        # The one ended with /exit stays ended, as does the one from four days ago.
        for sid in ("exited", "aged"):
            with self.subTest(sid=sid):
                self.assertEqual((self.state(sid), len(self.launches(sid))), ("parked", 1))

    def test_host_log_says_what_happened_to_each_chat_and_why(self):   # G4
        for sid in ("busy", "asked", "waiting", "exited", "aged"):
            self.window_chat(sid)
        for sid, prompt in (("busy", "Fix the coupon bug"), ("asked", "Rename the lesson files"),
                            ("waiting", "Drop the old tables")):
            transcript = Path(self.db.get("sessions", sid)["transcript"])
            host_fakes.begin_turn(transcript, prompt, replied=sid != "asked")
            if sid == "waiting":
                host_fakes.call_tool(transcript, "AskUserQuestion")
            host_fakes.spool_hook(self.cfg, sid, "UserPromptSubmit", prompt=prompt, permission_mode="auto")
        self.last_active("aged", 4 * 86400)
        host_fakes.spool_hook(self.cfg, "exited", "SessionEnd", reason="prompt_input_exit")
        with self.assertLogs("relay.host", "INFO") as logged:
            self.ingest.poll()
            for sid in ("busy", "asked", "waiting", "aged"):
                self.end_program(sid)
            self.sessions.reap()
        said = "\n".join(logged.output)
        for line in ("ingest: exited ended (prompt_input_exit), so it rests as parked",
                     "aged rests as parked: no prompt or reply in three days",
                     "brought busy back under plan a", "brought asked back under plan a",
                     "busy carries its cut-off turn on after its program ended: Claude had begun to answer, so Relay "
                     "sends its continue message",
                     "asked's cut-off turn doesn't carry on after its program ended: Claude hadn't begun to answer, so "
                     "Charles is told",
                     "waiting's cut-off turn doesn't carry on after its program ended: Claude was waiting for "
                     "Charles, who's told"):
            with self.subTest(line=line):
                self.assertIn(line, said)
        for asked in ("Fix the coupon bug", "Rename the lesson files", "Drop the old tables"):
            self.assertNotIn(asked, said)  # what Charles said never goes in the log

    def test_a_restart_of_the_mini_brings_its_chats_back(self):   # E1 (hunt 2A §1)
        pids = {sid: self.window_chat(sid) for sid in ("calm", "busy")}
        host_fakes.set_mode(self.cfg, hold_turn=True)  # Claude has begun to answer, and the turn runs on
        self.ask("busy", "Fix the coupon bug")
        self.wait_state("busy", "running")
        host_fakes.set_mode(self.cfg)
        # Restart…: every program gets SIGTERM, and Claude Code runs SessionEnd with reason "other" before it goes,
        # as 2.1.330 does. Then tmux goes too.
        for pid in pids.values():
            os.kill(pid, signal.SIGTERM)
        host_fakes.wait_until(lambda: not any(alive(pid) for pid in pids.values()), message="a program outlived it")
        host_fakes.end_tmux(self.tmux)
        ends = [json.loads(line)["data"].get("reason") for sid in pids
                for line in (self.cfg.spool / f"{sid}.jsonl").read_text().splitlines()
                if json.loads(line)["event"] == "SessionEnd"]
        self.assertEqual(ends, ["other", "other"])
        # At login Relay Host starts again: it reads the spool, then brings back what ended (HostApp.startup).
        self.tmux.ensure_server()
        self.ingest.poll()
        self.assertEqual(self.sessions.revive(), ["calm", "busy"])
        self.assertEqual(self.sessions.reap(), [])
        # Both come back in Remote Control, and the turn Claude was answering carries on.
        self.wait(lambda: self.prompts_to("busy") == ["Fix the coupon bug", CONTINUE],
                  "the cut-off turn never carried on")
        self.wait(lambda: self.state("calm") == "idle" and self.launches("calm", 2), "the idle chat never came back")
        self.assertEqual((self.prompts_to("calm"), self.host_notices()), ([], []))

    def test_only_charles_ending_a_chat_rests_it_at_once(self):   # E1 (hunt 2A §1)
        folder = Folders(self.db, self.cfg).add(str(self.project))
        server = folder["window"]
        self.tmux.open(server, ["/bin/sleep", "60"], self.project)  # the folder's server, still at work
        ended = lambda sid, **data: (self.from_another_program(sid, "SessionEnd", **data) if
                                     self.db.get("sessions", sid)["remote"] == "server" else
                                     host_fakes.spool_hook(self.cfg, sid, "SessionEnd", **data), self.ingest.poll())
        # /exit, /clear or a sign-out: Charles ended it, so it rests, a window's or a server's.
        for reason in ("prompt_input_exit", "clear", "logout"):
            for remote in ("window", "server"):
                with self.subTest(reason=reason, remote=remote):
                    sid = f"{remote}-{reason}"
                    self.remote_chat(sid, state="running", remote=remote)
                    ended(sid, reason=reason)
                    self.assertEqual(self.state(sid), "stopped")
        # Told to end, by a restart of the mini or tmux going: a window's chat is left for the reaper to bring back, as
        # after a crash, and so is a server's chat once that server has gone with it. A server's chat its server ends
        # while it serves on, as one archived in Claude's apps, rests once it's clear that server isn't stopping (G1).
        self.remote_chat("window-told", state="running", remote="window")
        ended("window-told", reason="other")
        self.remote_chat("archived", state="idle")
        ended("archived", reason="other")
        self.assertEqual(self.sessions.rest_ended(now=time.time() + ENDED_WAIT), ["archived"])
        self.tmux.stop(server)
        self.remote_chat("server-gone", state="running")
        ended("server-gone", reason="other")
        self.assertEqual([self.state(sid) for sid in ("window-told", "archived", "server-gone")],
                         ["running", "parked", "running"])

    def test_a_chat_window_that_keeps_ending_waits_to_be_brought_back_by_hand(self):
        self.window_chat("flaky")
        self.end_program("flaky")
        self.assertEqual(self.sessions.reap(), [])  # it crashed, so it comes back
        self.wait_state("flaky", "idle")
        self.end_program("flaky")
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.sessions.reap(), ["flaky"])  # again, within minutes: it rests
        self.assertIn("flaky ended again", logged.output[0])
        self.assertEqual((self.state("flaky"), len(self.launches("flaky"))), ("parked", 2))
        self.sessions.queue_continue("flaky", "p1")  # nor does a continue message waiting for it start it
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.state("flaky"), len(self.launches("flaky"))), ("parked", 2))
        # A resume by hand starts it, and a crash a few minutes after its last return brings it back again.
        self.sessions.resume("flaky")
        with self.assertLogs("relay.host", "WARNING") as logged:
            self.wait_prompt("p1", "failed")  # it was for the program that ended, and never goes into this one
        self.assertIn("a continue message for flaky was queued for an earlier program", logged.output[0])
        self.wait_state("flaky", "idle")
        self.db.upsert("sessions", {"id": "flaky", "revived": time.time() - REVIVE_AGAIN_SECONDS - 1})
        self.end_program("flaky")
        self.assertEqual(self.sessions.reap(), [])
        self.assertEqual(len(self.launches("flaky", 4)), 4)

    def test_a_turn_that_keeps_ending_its_program_carries_on_once(self):
        self.window_chat("looping")
        host_fakes.set_mode(self.cfg, hold_turn=True)
        self.ask("looping", "Run the long migration")
        self.wait_state("looping", "running")
        self.end_program("looping")
        self.assertEqual(self.sessions.reap(), [])  # cut off mid-turn: it comes back and carries on
        self.wait(lambda: self.prompts_to("looping") == ["Run the long migration", CONTINUE]
                  and self.state("looping") == "running", "the turn never carried on")
        # Minutes later the turn ends its program again, with nothing typed since it came back: it waits, stopped.
        self.db.upsert("sessions", {"id": "looping", "last_activity": time.time() - 600,
                                    "revived": time.time() - REVIVE_AGAIN_SECONDS - 1})
        self.end_program("looping")
        with self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.reap(), ["looping"])
        self.assertEqual((self.state("looping"), len(self.launches("looping"))), ("stopped", 2))
        self.assertEqual(self.host_notices()[-1], "Claude Code stopped mid-turn in gleam: Run the long migration. "
                                                  "Bring it back on the mini with: python3 -m Host resume looping")
        self.assertEqual([p["text"] for p in self.db.rows("prompts") if p["text"] == CONTINUE], [CONTINUE])
        # Once Charles types in it again, a turn cut off carries on again.
        self.sessions.resume("looping")
        self.wait_state("looping", "idle")
        host_fakes.begin_turn(Path(self.db.get("sessions", "looping")["transcript"]), "Try the migration again")
        host_fakes.spool_hook(self.cfg, "looping", "UserPromptSubmit", prompt="Try the migration again")
        self.wait_state("looping", "running")
        self.db.upsert("sessions", {"id": "looping", "revived": time.time() - REVIVE_AGAIN_SECONDS - 1})
        self.end_program("looping")
        self.assertEqual(self.sessions.reap(), [])
        self.wait(lambda: self.prompts_to("looping")[-1:] == [CONTINUE] and len(self.prompts_to("looping")) == 3,
                  "the turn never carried on again")

    def test_a_window_that_ends_before_claude_answers_comes_back_without_carrying_on(self):   # Ruling 21
        self.window_chat("thinking")
        host_fakes.set_mode(self.cfg, first_think=True)
        self.ask("thinking", "Count to three thousand")
        self.wait_state("thinking", "running")
        host_fakes.set_mode(self.cfg)
        # Its program ends before Claude's first reply, with nothing on screen to read once it's gone. Charles may
        # have stopped it there, which leaves no mark, so the transcript alone can't say the turn was cut.
        self.end_program("thinking")
        self.assertEqual(self.sessions.reap(), [])  # it comes back
        self.wait_state("thinking", "idle")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts_to("thinking"), ["Count to three thousand"])
        self.assertEqual(self.host_notices(), [
            "gleam: Count to three thousand ended before Claude answered its last prompt, so Relay didn't send it on "
            "when it came back. Send it again if you still want it."])

    def test_a_turn_that_finished_though_its_stop_hook_was_lost_never_carries_on(self):   # E2 (hunt 2B I1)
        self.window_chat("done")
        self.tmux.paste("done", "Rename the lesson files")  # from Charles's phone, as Claude's apps send it
        self.tmux.enter("done")
        transcript = Path(self.db.get("sessions", "done")["transcript"])
        self.wait(lambda: "turn_duration" in transcript.read_text(), "the turn never ended")
        # Claude answered and the turn ended, but its Stop hook never reached the spool (a full disk, say): by its
        # hooks the chat is still running.
        self.wait_state("done", "idle")
        set_state(self.db, "done", "running")
        # A server's chat in the same state, which no screen of Relay's shows.
        self.remote_chat("served", state="running")
        served = Path(self.db.get("sessions", "served")["transcript"])
        host_fakes.begin_turn(served, "Run the migration", replied=False)
        host_fakes.finish_turn(served, "Migrated.")
        self.assertEqual(self.sessions.turns_under_way(), [])
        self.assertEqual(self.state("served"), "idle")  # its turn is over, though no hook said so
        set_state(self.db, "done", "running")
        self.end_program("done")
        self.assertEqual(self.sessions.reap(), [])  # it comes back, and its finished turn isn't carried on
        self.wait(lambda: self.state("done") == "idle" and self.launches("done", 2), "the chat never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts_to("done"), self.host_notices()), (["Rename the lesson files"], []))

    def test_a_turn_stopped_before_claudes_first_reply_isnt_under_way_however_its_box_is_drawn(self):   # E8
        self.window_chat("drafted")
        host_fakes.set_mode(self.cfg, first_think=True)  # Claude hasn't begun to answer: nothing is recorded yet
        self.tmux.paste("drafted", "Count from 1 to 3000,\none number per line")  # from Charles's phone
        self.tmux.enter("drafted")
        self.wait_state("drafted", "running")
        self.tmux.send_keys("drafted", "Escape")  # he stops it: the prompt goes back in the box, two lines of it
        host_fakes.wait_until(lambda: "  one number per line" in self.tmux.capture("drafted", lines=0))
        host_fakes.set_mode(self.cfg)
        # A server's chat stopped as early has no screen: its prompt with nothing after it for longer than a first
        # think takes says the same.
        self.remote_chat("served", state="running")
        host_fakes.begin_turn(Path(self.db.get("sessions", "served")["transcript"]), "Rename the lesson files",
                              replied=False, at=time.time() - FIRST_THINK - 60)
        self.remote_chat("thinking", state="running")
        host_fakes.begin_turn(Path(self.db.get("sessions", "thinking")["transcript"]), "Plan the migration",
                              replied=False, at=time.time() - 60)
        self.assertEqual(self.sessions.turns_under_way(), ["thinking"])
        self.last_active("drafted", 4 * 86400)  # and a window like it, quiet for days, is closed as idle
        self.assertEqual(self.sessions.close_idle(), ["drafted"])

    def test_a_turn_carries_on_whatever_mode_it_ran_in_unless_it_waited_for_charles(self):   # E13, Ruling 36
        waiting = {"asking": ("AskUserQuestion", None), "approving": ("ExitPlanMode", None)}
        carried = {"planning": ("EnterPlanMode", None), "plan": (None, "plan"), "accepting": (None, "acceptEdits"),
                   "auto": (None, "auto"), "manual": (None, "manual"), "busy": (None, None)}
        cases = {**waiting, **carried}
        for sid, (tool, mode) in cases.items():
            self.window_chat(sid)
            transcript = Path(self.db.get("sessions", sid)["transcript"])
            host_fakes.begin_turn(transcript, f"Clean up {sid}")  # Claude had begun to answer
            if tool:
                host_fakes.call_tool(transcript, tool)
            host_fakes.spool_hook(self.cfg, sid, "UserPromptSubmit", prompt=f"Clean up {sid}",
                                  permission_mode=mode or "bypassPermissions")
        self.wait(lambda: {self.state(sid) for sid in cases} == {"running"}, "the turns never ran")
        for sid in cases:
            self.end_program(sid)  # a crash, mid-turn
        self.assertEqual(self.sessions.reap(), [])  # each comes back, in bypass
        self.wait(lambda: all(self.prompts_to(sid) == [CONTINUE] for sid in carried), "a cut-off turn never carried on")
        self.wait(lambda: {self.state(sid) for sid in waiting} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual({sid: self.prompts_to(sid) for sid in cases},
                         {**dict.fromkeys(waiting, []), **dict.fromkeys(carried, [CONTINUE])})
        waited = ("ended while Claude was waiting for you, so Relay didn't carry it on when it came back. Reply to "
                  "Claude there if you still want it to go on.")
        self.assertEqual(sorted(self.host_notices()), [f"gleam: Clean up approving {waited}",
                                                       f"gleam: Clean up asking {waited}"])

    def test_a_chat_with_background_work_still_running_counts_as_under_way(self):   # G5
        # A stop would cut it, as a move did a real chat's shell: a restart Relay chooses the moment of waits for it.
        self.window_chat("watching")
        for sid in ("building", "finished", "compacted"):
            self.remote_chat(sid)
        for sid in ("watching", "building", "finished", "compacted"):
            host_fakes.run_in_background(Path(self.db.get("sessions", sid)["transcript"]), f"b-{sid}")
        host_fakes.background_done(Path(self.db.get("sessions", "finished")["transcript"]), "b-finished")
        host_fakes.spool_hook(self.cfg, "compacted", "SessionStart", source="compact")  # the same program goes on
        self.ingest.poll()
        self.window_chat("resumed")  # its transcript names work its last program started, which ended with it
        host_fakes.run_in_background(Path(self.db.get("sessions", "resumed")["transcript"]), "b-resumed",
                                     at=self.db.get("sessions", "resumed")["launched"] - 60)
        self.assertEqual(sorted(self.sessions.turns_under_way()), ["building", "compacted", "watching"])
        host_fakes.background_done(Path(self.db.get("sessions", "watching")["transcript"]), "b-watching")
        self.assertEqual(sorted(self.sessions.turns_under_way()), ["building", "compacted"])

    def test_background_work_is_read_once_while_its_transcript_stays_as_it_was(self):   # G fix round, Minor 3
        # A release waiting on it looks every 5 s: an unchanged transcript isn't read again each time, and one that
        # has grown only from where the last read stopped (restart-background).
        self.remote_chat("building")
        transcript = Path(self.db.get("sessions", "building")["transcript"])
        host_fakes.run_in_background(transcript, "b-build")
        with mock.patch.object(transcripts, "json", wraps=json) as parsing:
            for _ in range(3):
                self.assertEqual(self.sessions.turns_under_way(), ["building"])
            self.assertEqual(parsing.loads.call_count, 1)  # the line that names the shell, once
            host_fakes.background_done(transcript, "b-build")
            self.assertEqual(self.sessions.turns_under_way(), [])
            self.assertEqual(parsing.loads.call_count, 2)  # and the notification written since

    def test_a_chat_taken_up_at_a_compaction_counts_only_its_own_programs_work(self):   # fix round 1
        # A server's chat Relay first takes up at a compaction's SessionStart, which doesn't say when its program
        # started, has no last_start. Any program after that one would have sent a SessionStart of its own, so that
        # program is its own, and it started before Relay took the chat up: work an earlier program left unfinished
        # can't hold a release, and its own program's does.
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / "adopted.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        host_fakes.run_in_background(transcript, "a-left", at=now - 3 * 86400, agent=True)  # never said finished
        taken_up = now - 60
        record = {"t": taken_up, "event": "SessionStart", "relay": None, "config": str(self.cfg.plan_dir("a")),
                  "data": {"session_id": "adopted", "hook_event_name": "SessionStart", "source": "compact",
                           "cwd": str(self.project), "transcript_path": str(transcript)}}
        with open(self.cfg.spool / "adopted.jsonl", "a") as stream:
            stream.write(json.dumps(record) + "\n")
        self.ingest.poll()
        row = self.db.get("sessions", "adopted")
        self.assertEqual((row["remote"], row["state"], row["last_start"], row["created"]),
                         ("server", "idle", None, taken_up))
        host_fakes.run_in_background(transcript, "b-dev", agent=False)  # its own program's: a dev server
        self.assertEqual(self.sessions.background(row), ["b-dev"])
        self.assertEqual(self.sessions.turns_under_way(servers_only=True), ["adopted"])
        host_fakes.background_done(transcript, "b-dev")
        self.assertEqual(self.sessions.background(row), [])
        self.assertEqual(self.sessions.turns_under_way(servers_only=True), [])  # the earlier program's holds nothing

    def test_work_started_before_the_transcripts_last_4_mb_keeps_its_chat_under_way(self):   # restart-background
        # The reel chat: its server's program started 20 agents, and its transcript ran to 14 MB. A restart waits for
        # every one still running, as Claude's apps show them, not only those named in the transcript's last 4 MB.
        self.remote_chat("reels")
        transcript = Path(self.db.get("sessions", "reels")["transcript"])
        host_fakes.run_in_background(transcript, "a-reel", agent=True)
        host_fakes.ordinary_turns(transcript, PAST_TAIL)
        row = self.db.get("sessions", "reels")
        self.assertEqual(self.sessions.background(row), ["a-reel"])
        self.assertEqual(self.sessions.turns_under_way(servers_only=True), ["reels"])  # a release's restart waits
        self.assertEqual(self.sessions.turns_under_way(), ["reels"])  # and a settings restart
        host_fakes.background_done(transcript, "a-reel")
        self.assertEqual(self.sessions.background(row), [])
        self.assertEqual(self.sessions.turns_under_way(), [])

    def test_turns_under_way_are_those_running_or_about_to_carry_on(self):   # Ruling 21 and 22
        for sid in ("running", "unanswered", "continuing", "calm"):
            self.window_chat(sid)
        host_fakes.set_mode(self.cfg, first_think=True)
        for sid in ("running", "unanswered"):
            self.ask(sid, "Count to three thousand")
            self.wait_state(sid, "running")
        self.tmux.send_keys("unanswered", "Escape")  # stopped before Claude's first reply: idle on its screen
        host_fakes.wait_until(lambda: "❯ Count to three thousand" in self.tmux.capture("unanswered", lines=0))
        self.remote_chat("served", state="running")  # a server's chat, known by its hooks alone
        # A continue message waiting to be pasted: a cut-off turn about to carry on.
        self.sessions.queue_continue("continuing", "p-continue")
        self.assertEqual(sorted(self.sessions.turns_under_way()), ["continuing", "running", "served"])

    def test_a_chat_that_cant_start_again_rests_with_a_reason(self):
        for sid in ("broken", "fine"):
            self.window_chat(sid)
            self.end_program(sid)
        real = self.sessions.resume_remote

        def launch(sid, plan_id):
            if sid == "broken":
                raise TmuxError("tmux new-window failed (exit 1): server exited unexpectedly")
            return real(sid, plan_id)
        with mock.patch.object(self.sessions, "resume_remote", side_effect=launch), \
                self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.sessions.reap(), ["broken"])  # and the next chat still comes back
        self.assertIn("couldn't bring broken back", logged.output[0])
        row = self.db.get("sessions", "broken")
        self.assertEqual(row["state"], "stopped")
        self.assertIsNotNone(row["revived"])  # noted before the launch, so it isn't tried again at once
        states = [e["data"] for e in self.db.events_after(0, 10000)
                  if e["session"] == "broken" and e["type"] == "session.state"]
        self.assertEqual(states[-1], {"state": "stopped", "error": "start_failed"})
        self.assertEqual(self.host_notices(), [
            "Relay couldn't start gleam again. Try again on the mini with: python3 -m Host resume broken"])
        self.assertEqual(len(self.launches("fine", 2)), 2)
        # At startup too: a chat that can't start again rests, and the host carries on.
        self.window_chat("unwritable")
        self.end_program("unwritable")
        with mock.patch.object(self.plans, "trust", side_effect=OSError(28, "No space left on device")), \
                self.assertLogs("relay.host", "WARNING") as logged:
            self.assertEqual(self.sessions.revive(), [])
        self.assertIn("couldn't bring unwritable back", logged.output[0])
        self.assertEqual(self.state("unwritable"), "stopped")

    def test_a_chat_that_cant_start_again_with_a_continue_message_waiting_gets_one_notice(self):
        self.window_chat("broken")
        self.sessions.settle = 30.0  # a move's continue message is still waiting when its program ends
        self.sessions.queue_continue("broken", "p-continue")
        self.end_program("broken")
        failed = TmuxError("tmux new-window failed (exit 1): server exited unexpectedly")
        with mock.patch.object(self.sessions, "resume_remote", side_effect=failed), \
                self.assertLogs("relay.host", "WARNING"):
            self.assertEqual(self.sessions.reap(), ["broken"])
        self.assertEqual((self.state("broken"), self.db.get("prompts", "p-continue")["status"]), ("stopped", "failed"))
        # One notice says it all, its cut-off turn too, and how to bring the chat back.
        notices = [(e["session"], e["data"]["text"]) for e in self.db.events_after(0, 10000) if e["type"] == "notice"]
        self.assertEqual(notices, [(None, "Relay couldn't start gleam again, and its cut-off turn won't carry on. Try "
                                          "again on the mini with: python3 -m Host resume broken")])
        self.assertEqual(self.waiting(), ["broken"])

    def test_a_chat_that_waits_for_charles_is_kept_for_a_screen_that_connects_later(self):
        for sid in ("first", "second"):
            self.window_chat(sid)
            self.db.upsert("sessions", {"id": sid, "revived": time.time()})  # it came back a moment ago
            self.end_program(sid)  # and ends again, as no screen is connected: it rests, stopped mid-turn
            set_state(self.db, sid, "running")
            with self.assertLogs("relay.host", "WARNING"):
                self.sessions.reap()
        first, second = self.sessions.notices()
        self.assertEqual([(n["type"], n["session"], n["data"]["level"], n["data"]["chat"]) for n in (first, second)],
                         [("notice", None, "warn", "first"), ("notice", None, "warn", "second")])
        self.assertEqual(first["data"]["text"], "Claude Code stopped mid-turn in gleam. Bring it back on the mini "
                                                "with: python3 -m Host resume first")
        # Charles dismissed one: no screen is told again.
        self.sessions.dismiss(second["seq"])
        self.assertEqual(self.waiting(), ["first"])
        with self.assertRaises(HostError) as gone:
            self.sessions.dismiss(second["seq"])
        self.assertEqual(gone.exception.status, 404)
        # A day on, a screen that connects isn't told of it: python3 -m Host ls still lists it.
        self.assertEqual(self.sessions.notices(now=first["t"] + WAITING_SECONDS + 1), [])
        # Once it runs again, whatever starts it, nothing waits.
        set_state(self.db, "first", "idle")
        self.assertEqual(self.sessions.notices(), [])


    def test_every_warning_reaches_a_screen_that_connects_later_until_its_dismissed(self):   # E12
        # A revival at night cuts a turn Claude hadn't begun to answer, and another program takes up a chat while
        # Relay's window for it won't close: no screen is connected to hear either.
        self.sessions.tell_unanswered({"id": "7f3c9a1e", "cwd": str(self.project), "title": "Fix the login screen"},
                                      "end")
        self.db.add_event(None, "notice", {"text": "Moved to Plan B", "level": "info"})  # said once, as it happens
        self.remote_chat("taken", state="running")
        self.db.upsert("sessions", {"id": "taken", "pid": 4242})
        with mock.patch.object(self.tmux, "stop", return_value=False):
            with self.assertLogs("relay.host", "WARNING"):
                self.assertFalse(self.sessions.yield_window(self.db.get("sessions", "taken")))
        texts = [notice["data"]["text"] for notice in self.sessions.notices()]
        self.assertEqual(texts, [
            "gleam: Fix the login screen ended before Claude answered its last prompt, so Relay didn't send it on "
            "when it came back. Send it again if you still want it.",
            "gleam was opened in another program on the mini, but Relay's own window for it won't close, so both "
            "have it open. Relay keeps trying. See it with: python3 -m Host attach taken"])
        # Charles dismisses one on any screen: no screen is shown it again, nor can it be dismissed twice.
        unanswered, _ = self.sessions.notices()
        self.sessions.dismiss(unanswered["seq"])
        self.assertEqual(len(self.sessions.notices()), 1)
        for seq in (unanswered["seq"], self.db.last_seq() + 1):
            with self.assertRaises(HostError) as refused:
                self.sessions.dismiss(seq)
            self.assertEqual(refused.exception.status, 404)
        info = next(e for e in self.db.events_after(0, 1000) if e["data"].get("level") == "info")
        with self.assertRaises(HostError):
            self.sessions.dismiss(info["seq"])  # nothing keeps an info notice for later
        # A day on, a screen that connects isn't told of it.
        self.assertEqual(self.sessions.notices(now=time.time() + WAITING_SECONDS + 1), [])


if __name__ == "__main__":
    unittest.main()
