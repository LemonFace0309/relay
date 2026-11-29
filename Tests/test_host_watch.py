"""python3 -m Host watch: the live screen of what Relay is doing on the mini, read from Relay Host's own records."""
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import pty
import random
import re
import select
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import textwrap
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import cli, transcripts, watch  # noqa: E402
from Host.config import HostConfig  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.transcripts import background_work  # noqa: E402

NOW = 1_790_000_000.0
FIRST = "7f3c9a1e-0000-4000-8000-000000000001"
SECOND = "7f3c9a1e-0000-4000-8000-000000000002"
THIRD = "7f3c9a1e-0000-4000-8000-000000000003"
RELAY = "/Users/charles/Developer/relay"
SERVED = [{"name": "relay", "path": RELAY, "spawn": "same-dir", "window": "rc-relay-3f9a1b"},
          {"name": "gleam", "path": "/Users/charles/Developer/gleam", "spawn": "same-dir", "window": "rc-gleam-0c1d2e"}]
WINDOWS = {"relay": ("@0", False), "rc-relay-3f9a1b": ("@1", False), "rc-gleam-0c1d2e": ("@2", False),
           SECOND: ("@5", False), "usage-a": ("@7", False)}


def row(sid=FIRST, **fields) -> dict:
    """A session's row as host.db keeps it: a chat begun in Claude's apps, running in relay's server, idle a minute."""
    base = {"id": sid, "plan": "a", "cwd": RELAY, "title": "Run ls with Bash, write ok", "state": "idle",
            "created": NOW - 600, "updated": NOW - 60, "last_activity": NOW - 60, "transcript": None,
            "remote": "server", "archived": 0}
    base.update(fields)
    return base


def listed(*rows, windows=WINDOWS, served=SERVED, waits=lambda row: False, written=lambda row: None, **work) -> list:
    return watch.chats(list(rows), windows, served, NOW, waits=waits, written=written, **work)


def text(segments) -> str:
    return "".join(part for part, _ in segments)


class ChatTests(unittest.TestCase):
    def test_states_read_in_plain_words(self):
        words = {"running": "working", "idle": "idle", "starting": "starting", "needs_you": "needs you",
                 "error": "failed", "parked": "parked", "stopped": "stopped"}
        for state, word in words.items():
            self.assertEqual(watch.chat_state({"state": state}), word, state)
        self.assertEqual(watch.chat_state({"state": "running"}, waits=True), "needs you")
        self.assertEqual(watch.chat_state({"state": "idle"}, waits=True), "idle")  # only a turn can wait on Charles

    def test_a_running_chat_whose_question_or_plan_waits_for_charles_needs_you(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        asking, planning, working = tmp / "asking.jsonl", tmp / "planning.jsonl", tmp / "working.jsonl"
        for transcript in (asking, planning, working):
            host_fakes.begin_turn(transcript, "Look into it")
        host_fakes.call_tool(asking, "AskUserQuestion")
        host_fakes.call_tool(planning, "ExitPlanMode")
        host_fakes.call_tool(working, "Bash", {"command": "ls"})
        chats = watch.chats([row(FIRST, state="running", transcript=str(asking)),
                             row(SECOND, state="running", transcript=str(planning)),
                             row(THIRD, state="running", transcript=str(working))], {}, [], NOW)
        self.assertEqual({chat.id: chat.state for chat in chats},
                         {FIRST: "needs you", SECOND: "needs you", THIRD: "working"})

    def test_a_live_chat_shows_however_long_ago_it_was_active(self):
        (chat,) = listed(row(state="idle", updated=NOW - 3 * 86400, last_activity=NOW - 3 * 86400))
        self.assertTrue(chat.live)
        self.assertEqual(chat.state, "idle")

    def test_a_parked_or_stopped_chat_shows_for_an_hour_after_it_stopped(self):
        chats = listed(row(FIRST, state="parked", updated=NOW - 3599, last_activity=NOW - 4000),
                       row(SECOND, state="stopped", updated=NOW - 1800, last_activity=NOW - 1800),
                       row(THIRD, state="parked", updated=NOW - 3601, last_activity=NOW - 3601))
        self.assertEqual([chat.id for chat in chats], [SECOND, FIRST])
        self.assertFalse(any(chat.live for chat in chats))

    def test_newest_activity_first(self):
        chats = listed(row(FIRST, last_activity=NOW - 300, updated=NOW - 300),
                       row(SECOND, last_activity=NOW - 900, updated=NOW - 30, remote="window"),  # its state changed
                       row(THIRD, state="running", last_activity=NOW - 600, updated=NOW - 600,
                           transcript="/x/third.jsonl"),
                       written=lambda row: NOW - 5 if row["id"] == THIRD else None)  # Claude wrote 5 s ago
        self.assertEqual([chat.id for chat in chats], [THIRD, SECOND, FIRST])
        self.assertEqual([round(NOW - chat.active) for chat in chats], [5, 30, 300])

    def test_a_chat_its_folders_server_runs_is_in_claude_ai_and_shows_that_server(self):
        (chat,) = listed(row(remote="server", cwd=RELAY + "/.claude/worktrees/fix-it"))
        self.assertTrue(chat.in_apps)
        self.assertEqual((chat.folder, chat.server, chat.window), ("relay", "relay", "@1"))

    def test_a_chat_in_a_window_of_its_own_shows_that_window_while_it_has_one(self):
        own, gone = listed(row(SECOND, remote="window", updated=NOW - 10),
                           row(THIRD, remote="window", updated=NOW - 20))
        self.assertFalse(own.in_apps)
        self.assertEqual(own.window, "@5")
        self.assertIsNone(gone.window)

    def test_how_long_ago_in_its_largest_unit(self):
        for seconds, said in ((0, "0s"), (12, "12s"), (59.9, "59s"), (60, "1m"), (3599, "59m"), (3600, "1h"),
                              (86399, "23h"), (3 * 86400, "3d"), (-5, "0s")):
            self.assertEqual(watch.ago(seconds), said, seconds)

    def test_a_chat_row_reads_its_mark_state_folder_title_where_and_age(self):
        (chat,) = listed(row(state="running", updated=NOW - 12, last_activity=NOW - 12))
        line = watch.chat_line(chat, NOW, width=100, folder_width=6)
        self.assertEqual(text(line), "  ● working    relay   " + "Run ls with Bash, write ok".ljust(57)
                         + "  in claude.ai   12s")
        self.assertEqual(line[1], ("●", "green"))

    def test_a_chat_row_cuts_a_long_title_to_its_room(self):
        (chat,) = listed(row(remote="window", title="A title far longer than the room this narrow row has for it"))
        shown = text(watch.chat_line(chat, NOW, width=60, folder_width=5))
        self.assertEqual(len(shown), 60)
        self.assertIn("relay  A title far longe…  ", shown)
        self.assertTrue(shown.endswith(" 1m"))

    def test_a_rested_chats_row_is_dimmed_and_an_untitled_one_says_so(self):
        (chat,) = listed(row(state="parked", title=None, updated=NOW - 120))
        line = watch.chat_line(chat, NOW, width=100, folder_width=5)
        self.assertIn("untitled", text(line))
        self.assertEqual({tone for part, tone in line if part.strip()}, {"dim"})


class WorkTests(unittest.TestCase):
    """The background work a live chat's program runs, its subagents and background shells, read from its transcript
    as Relay counts it when a restart waits for it (Host.transcripts.background_work)."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.transcript = tmp / f"{FIRST}.jsonl"

    def chat(self, **fields) -> watch.Chat:
        (chat,) = listed(row(transcript=str(self.transcript), **fields))
        return chat

    def test_the_words_for_subagents_shells_and_both(self):
        for (agents, shells), full, short in (((1, 0), "1 subagent working", "1 subagent"),
                                              ((9, 0), "9 subagents working", "9 subagents"),
                                              ((0, 1), "1 background shell", "1 shell"),
                                              ((0, 2), "2 background shells", "2 shells"),
                                              ((9, 1), "9 subagents, 1 shell working", "9 subagents, 1 shell"),
                                              ((1, 2), "1 subagent, 2 shells working", "1 subagent, 2 shells"),
                                              ((0, 0), "", "")):
            self.assertEqual(watch.work_words(agents, shells), full)
            self.assertEqual(watch.work_words(agents, shells, short=True), short)
            self.assertTrue(full.isascii())  # the same in a terminal that isn't UTF-8

    def test_a_live_chat_counts_the_subagents_and_shells_its_program_runs(self):
        host_fakes.run_in_background(self.transcript, "bdtaoz5og")  # a shell
        for agent in ("a71a32e2b6", "a9c4e1f00d"):
            host_fakes.run_in_background(self.transcript, agent, agent=True)
        for state in ("idle", "running", "needs_you", "starting", "error"):
            chat = self.chat(state=state)
            self.assertEqual((chat.agents, chat.shells), (2, 1), state)
        self.assertEqual(len(background_work(str(self.transcript))), 3)  # what a restart would wait for

    def test_work_claude_code_says_has_finished_no_longer_counts(self):
        host_fakes.run_in_background(self.transcript, "bdtaoz5og")
        for agent in ("a71a32e2b6", "a9c4e1f00d"):
            host_fakes.run_in_background(self.transcript, agent, agent=True)
        host_fakes.background_done(self.transcript, "a71a32e2b6")  # queued for Claude's next turn
        self.assertEqual((self.chat().agents, self.chat().shells), (1, 1))
        host_fakes.background_done(self.transcript, "bdtaoz5og", status="killed", how="attached")
        host_fakes.background_done(self.transcript, "a9c4e1f00d", status="failed", how="turn")
        self.assertEqual((self.chat().agents, self.chat().shells), (0, 0))

    def test_work_started_before_the_chats_program_doesnt_count(self):
        now = time.time()
        host_fakes.run_in_background(self.transcript, "a71a32e2b6", at=now - 120, agent=True)
        host_fakes.run_in_background(self.transcript, "a9c4e1f00d", at=now - 30, agent=True)
        host_fakes.run_in_background(self.transcript, "bdtaoz5og", at=now - 30)
        # As Sessions.background reads it: a server's chat's program started at its last SessionStart, a chat
        # window's when Relay started it.
        self.assertEqual((self.chat(remote="server", last_start=now - 60).agents,
                          self.chat(remote="server", last_start=now - 60).shells), (1, 1))
        self.assertEqual(self.chat(remote="window", launched=now - 60, last_start=now - 600).agents, 1)
        self.assertEqual(self.chat(remote="window", launched=now - 600, last_start=now - 60).agents, 2)
        self.assertEqual(self.chat(remote="server", last_start=now - 10).agents, 0)

    def test_a_parked_or_stopped_chat_shows_none(self):
        host_fakes.run_in_background(self.transcript, "a71a32e2b6", agent=True)  # its program ended with it
        for state in ("parked", "stopped"):
            chat = self.chat(state=state, updated=NOW - 60)
            self.assertEqual((chat.agents, chat.shells), (0, 0), state)
        work = mock.Mock(return_value=watch.Work(9, 1))
        listed(row(state="parked", updated=NOW - 60), work=work)
        work.assert_not_called()  # not even read

    def test_a_chat_was_active_when_its_running_subagents_last_wrote(self):
        for agent in ("a71a32e2b6", "a9c4e1f00d"):
            host_fakes.run_in_background(self.transcript, agent, agent=True)
        # Claude Code 2.1.332 keeps each subagent's transcript beside the chat's, with a .meta.json.
        subagents = self.transcript.with_suffix("") / "subagents"
        subagents.mkdir(parents=True)
        for agent, seconds in (("a71a32e2b6", 3), ("a9c4e1f00d", 40), ("ad0daff6bf", 1)):  # the last isn't running
            for suffix in (".jsonl", ".meta.json"):
                (subagents / f"agent-{agent}{suffix}").write_text("{}\n")
            os.utime(subagents / f"agent-{agent}.jsonl", (NOW - seconds, NOW - seconds))

        def ago():
            os.utime(self.transcript, (NOW - 600, NOW - 600))  # the chat's own last write
            (chat,) = watch.chats([row(transcript=str(self.transcript), updated=NOW - 900, last_activity=NOW - 900)],
                                  WINDOWS, SERVED, NOW)
            return round(NOW - chat.active)
        self.assertEqual(ago(), 3)
        host_fakes.background_done(self.transcript, "a71a32e2b6")
        self.assertEqual(ago(), 40)
        host_fakes.background_done(self.transcript, "a9c4e1f00d")
        self.assertEqual(ago(), 600)

    REELS = "Charles moved a batch of reel plans here from the old folder"

    def reels(self, **fields) -> watch.Chat:
        """The chat Charles asked about: a server's chat in claude-editing, idle, its program running 9 subagents."""
        chat = dict(id=FIRST, title=self.REELS, folder="claude-editing", state="idle", active=NOW - 3, live=True,
                    in_apps=True, server="claude-editing", window="@3", agents=9, shells=0)
        chat.update(fields)
        return watch.Chat(**chat)

    def test_a_chats_background_work_shows_between_its_title_and_where_it_runs(self):
        chats = (self.reels(),
                 self.reels(id=SECOND, title="Fix the build", folder="relay", state="working", active=NOW - 20,
                            in_apps=False, server=None, window="@5", agents=0, shells=1),
                 self.reels(id=THIRD, title="Tidy the README", folder="relay", state="parked", active=NOW - 600,
                            live=False, in_apps=False, server=None, window=None, agents=0))
        snap = snapshot(chats=chats, folders=())
        lines = [text(line.parts) for line in watch.screen(snap, f"chat:{FIRST}", 200, 24)]
        self.assertEqual(lines[3:6], [
            "› ● idle       claude-editing  " + self.REELS.ljust(127) + "  9 subagents working   in claude.ai    3s",
            "  ● working    relay           " + "Fix the build".ljust(127) + "  1 background shell  " + " " * 16
            + " 20s",
            "  ● parked     relay           " + "Tidy the README".ljust(127) + " " * 22 + " " * 16 + " 10m"])
        self.assertEqual({len(line) for line in lines[3:6]}, {200})
        (reels,) = [line for line in watch.screen(snap, None, 200, 24) if "9 subagents" in text(line.parts)]
        self.assertIn(("9 subagents working ", "green"), reels.parts)  # in the working colour

    def test_a_narrower_row_shortens_its_note_then_drops_it_before_where_and_how_long_ago(self):
        chat = self.reels()
        work = watch.work_columns([chat])

        def shown(width):
            return text(watch.chat_line(chat, NOW, width, 14, work))
        start, end = "  ● idle       claude-editing  ", "  in claude.ai    3s"
        self.assertEqual(shown(93), start + "Charles moved a bat…" + "  9 subagents working " + end)  # title 20
        self.assertEqual(shown(92), start + "Charles moved a batch of r…" + "  9 subagents " + end)  # full: 19
        self.assertEqual(shown(85), start + "Charles moved a bat…" + "  9 subagents " + end)
        self.assertEqual(shown(84), start + "Charles moved a batch of reel pl…" + end)  # short: 19, so none
        self.assertEqual(shown(52), start + "…" + end)
        self.assertEqual({width: len(shown(width)) for width in (93, 92, 85, 84, 52)},
                         {93: 93, 92: 92, 85: 85, 84: 84, 52: 52})
        # A count passing ten moves nothing: the column has room for ten subagents however many run.
        self.assertEqual(shown(200), text(watch.chat_line(chat._replace(agents=10), NOW, 200, 14, work))
                         .replace("10 subagents working", "9 subagents working "))


class BackgroundTests(unittest.TestCase):
    """Reading a live chat's transcript for its background work a little at a time, as the screen does every 2 s: a
    busy chat's transcript grows all the time, and runs to a hundred MB."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.transcript = tmp / "chat.jsonl"

    @staticmethod
    def parsing():
        """Every line Relay's transcript readers parse (Host.transcripts.record), counted."""
        return mock.patch.object(transcripts, "json", wraps=json)

    def test_a_second_read_parses_only_the_lines_written_since(self):
        for agent in ("a1", "a2", "a3"):
            host_fakes.run_in_background(self.transcript, agent, agent=True)  # two lines each: the call, its result
        reader = watch.Background(str(self.transcript), 0.0)
        with self.parsing() as parsing:
            self.assertEqual(reader.read(), [("a1", "agent"), ("a2", "agent"), ("a3", "agent")])
            first = parsing.loads.call_count
            self.assertEqual(reader.read(), [("a1", "agent"), ("a2", "agent"), ("a3", "agent")])
            self.assertEqual(parsing.loads.call_count, first)  # unchanged, so not read again
            host_fakes.background_done(self.transcript, "a2")  # one line
            host_fakes.run_in_background(self.transcript, "bdtaoz5og")  # two
            self.assertEqual(reader.read(), [("a1", "agent"), ("a3", "agent"), ("bdtaoz5og", "shell")])
            self.assertEqual(parsing.loads.call_count - first, 3)

    def test_a_replaced_or_shrunk_transcript_is_read_from_the_top(self):
        for agent in ("a1", "a2"):
            host_fakes.run_in_background(self.transcript, agent, agent=True)
        reader = watch.Background(str(self.transcript), 0.0)
        self.assertEqual(reader.read(), [("a1", "agent"), ("a2", "agent")])
        # Replaced: another file put in its place, longer, so only its inode says it's another.
        other = self.transcript.with_name("other.jsonl")
        for shell in ("b1", "b2", "b3"):
            host_fakes.run_in_background(other, shell)
        self.assertGreater(other.stat().st_size, self.transcript.stat().st_size)
        os.replace(other, self.transcript)
        self.assertEqual(reader.read(), [("b1", "shell"), ("b2", "shell"), ("b3", "shell")])
        # Shrunk: written over where it is, shorter.
        inode = self.transcript.stat().st_ino
        self.transcript.write_text("")
        host_fakes.run_in_background(self.transcript, "c1", agent=True)
        self.assertEqual(self.transcript.stat().st_ino, inode)
        self.assertEqual(reader.read(), [("c1", "agent")])

    def test_a_line_still_being_written_is_read_whole_once_it_ends(self):
        host_fakes.run_in_background(self.transcript, "a1", agent=True)
        whole = self.transcript.read_bytes()
        cut = whole.index(b'"toolUseResult"')  # partway through the record of what the call started
        self.transcript.write_bytes(whole[:cut])
        reader = watch.Background(str(self.transcript), 0.0)
        with self.parsing() as parsing:
            self.assertEqual(reader.read(), [])  # nothing started, as far as it's written
            before = parsing.loads.call_count
            with open(self.transcript, "ab") as stream:
                stream.write(whole[cut:])  # the rest of it, as Claude Code's write ends
            self.assertEqual(reader.read(), [("a1", "agent")])
            self.assertEqual(parsing.loads.call_count - before, 1)  # that line whole, and nothing before it again

    def test_it_counts_just_what_background_work_counts_as_the_transcript_grows(self):
        # Relay reads a transcript's last TRANSCRIPT_TAIL bytes (Host.transcripts._tail): 4 KB here in place of
        # 4 MB, so as the transcript grows, the bytes read move past work begun earlier and cut lines at their start.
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
                brace = whole.stat().st_size + len("cut")
                started = {"type": "user", "message": {"role": "user", "content": [
                               {"tool_use_id": "toolu_cut", "type": "tool_result", "content": "Async agent launched"}]},
                           "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "t-cut"},
                           "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now))}
                with open(whole, "a") as stream:
                    stream.write("cut" + json.dumps(started) + "\n")
        kinds["t-cut"] = "agent"
        data = whole.read_bytes()
        starts = [0] + [n + 1 for n, byte in enumerate(data) if byte == 10][:-1]
        # Where the transcript stands at each read: anywhere, as a write can stop mid-line; a line whole but for its
        # newline; just where a line starts or one byte past it at the start of what Relay reads; and nothing read
        # across three times that.
        points = set(rand.sample(range(1, len(data)), 60)) | {start - 1 for start in rand.sample(starts[1:], 20)}
        points |= {start + tail + extra for start in rand.sample(starts, 20) + [brace] for extra in (0, 1)}
        points.add(len(data))
        points = sorted(point for point in points if not len(data) * 0.25 < point < len(data) * 0.25 + 3 * tail)
        reader, found = watch.Background(str(self.transcript), since), {}
        with mock.patch.object(transcripts, "TRANSCRIPT_TAIL", tail):
            for point in (point for point in points if point <= len(data)):
                with open(self.transcript, "ab") as stream:
                    stream.write(data[self.transcript.stat().st_size if self.transcript.exists() else 0:point])
                found[point] = reader.read()
                self.assertEqual([task for task, _ in found[point]], background_work(str(self.transcript), since),
                                 f"at {point} bytes")
                self.assertEqual([kind for _, kind in found[point]], [kinds[task] for task, _ in found[point]])
        # Work the bytes read moved past stopped counting, finished or not, and the record cut where Relay began
        # reading counted only as it read as a record there.
        counted = {task for running in found.values() for task, _ in running}
        self.assertTrue(counted - done - {task for task, _ in found[len(data)]})
        self.assertIn(("t-cut", "agent"), found[brace + tail])
        self.assertNotIn(("t-cut", "agent"), found[brace + tail + 1])


BLOCKED = ("The Claude app on the mini serves gleam. Turn Remote Control off for it there, and Relay serves it again "
           "within 5 minutes.")


class FolderTests(unittest.TestCase):
    def test_each_folder_shows_what_relay_host_last_said_of_its_server(self):
        states = {"relay": {"name": "relay", "state": "serving", "detail": ""},
                  "gleam": {"name": "gleam", "state": "blocked", "detail": BLOCKED}}
        relay, gleam = watch.folder_rows(SERVED, states, WINDOWS)
        self.assertEqual(relay, watch.FolderRow("relay", RELAY, "serving", "", "@1"))
        self.assertEqual((gleam.state, gleam.detail, gleam.window), ("blocked", BLOCKED, "@2"))

    def test_a_folder_relay_host_has_said_nothing_of_is_stopped(self):
        relay, gleam = watch.folder_rows(SERVED, {}, WINDOWS)
        self.assertEqual((relay.state, gleam.state), ("stopped", "stopped"))

    def test_a_serving_folder_whose_server_has_gone_or_ended_is_stopped(self):
        states = {"relay": {"state": "serving", "detail": ""}, "gleam": {"state": "serving", "detail": ""}}
        windows = {"rc-relay-3f9a1b": ("@1", True)}  # its program ended; gleam's window has gone
        relay, gleam = watch.folder_rows(SERVED, states, windows)
        self.assertEqual((relay.state, relay.window), ("stopped", "@1"))
        self.assertEqual((gleam.state, gleam.window), ("stopped", None))

    def test_a_folder_row_reads_its_mark_state_name_and_what_relay_host_said(self):
        gleam = watch.FolderRow("gleam", "/x/gleam", "blocked", BLOCKED, "@2")
        line = watch.folder_line(gleam, width=80, folder_width=6)
        self.assertEqual(text(line), "  ● blocked    gleam   The Claude app on the mini serves gleam. Turn Remote "
                                     "Con…")
        self.assertEqual(len(text(line)), 80)
        self.assertEqual(line[1], ("●", "amber"))
        missing = watch.FolderRow("old", "/x/old", "error", "Folder not found: /Users/charles/Developer/old", None)
        self.assertTrue(text(watch.folder_line(missing, 100, 5)).endswith("Folder not found: ~/Developer/old"))
        self.assertEqual(text(watch.folder_line(watch.FolderRow("relay", RELAY, "serving", "", "@1"), 100, 5)),
                         "  ● serving    relay")


def plan(plan_id="a", label="c.liu0309", current=True, signed_in=True, status="ok", week=0.0, resets=None,
         expires=None, models=None) -> dict:
    """A plan as Relay Host's Plans.objects() gives it, and GET /v1/state: with `models` as its /usage screen read
    each model's own week, or without them, as a reading from before Relay read them."""
    usage = {"fiveHour": None, "sevenDay": None if week is None else {"usedPercentage": week, "resetsAt": resets},
             "observedAt": NOW - 60}
    if models is not None:
        usage["models"] = models
    return {"id": plan_id, "label": label, "priority": 0, "current": current, "signedIn": signed_in,
            "emailMasked": "c.•••@gmail.com", "subscription": "max", "status": status, "loginExpiresAt": expires,
            "usage": usage}


def folder(name, state="serving", detail="") -> watch.FolderRow:
    return watch.FolderRow(name, f"/x/{name}", state, detail, "@1")


def snapshot(**fields) -> watch.Snapshot:
    base = dict(now=NOW, plans=(plan(),), version="2.1.332", folders=tuple(folder(n) for n in "abcde"))
    base.update(fields)
    return watch.Snapshot(**base)


class HeaderTests(unittest.TestCase):
    def test_names_the_active_account_its_week_the_claude_code_and_the_folders_serving(self):
        self.assertEqual(text(watch.header(snapshot())),
                         "Relay · c.liu0309 active (week 0%) · Claude Code 2.1.332 · 5 folders serving")

    def test_counts_the_folders_serving_among_those_served(self):
        some = snapshot(folders=(folder("a"), folder("b", "starting"), folder("c", "blocked", BLOCKED)))
        self.assertTrue(text(watch.header(some)).endswith(" · 1 of 3 folders serving"))
        self.assertTrue(text(watch.header(snapshot(folders=(folder("a"),)))).endswith(" · 1 folder serving"))
        self.assertTrue(text(watch.header(snapshot(folders=()))).endswith(" · no folders served"))

    def test_the_week_is_unknown_before_its_reading_and_once_it_has_reset(self):
        def account(*plans):
            return text(watch.header(snapshot(plans=plans, version=None, folders=()))).split(" · ")[1]
        self.assertEqual(account(plan(week=41.7)), "c.liu0309 active (week 41%)")  # rounded down, as /usage reads
        self.assertEqual(account(plan(week=None)), "c.liu0309 active (week ?)")
        self.assertEqual(account(plan(week=100.0, resets=NOW - 1)), "c.liu0309 active (week ?)")
        self.assertEqual(account(plan("a", current=False), plan("b", label=" ", week=12.0)), "Plan B active (week 12%)")
        self.assertEqual(account(), "no account yet")

    def test_each_models_own_week_follows_the_week_when_the_reading_has_it(self):
        def account(*plans):
            return text(watch.header(snapshot(plans=plans, version=None, folders=()))).split(" · ")[1]
        week = NOW + 3600
        fable = {"usedPercentage": 3.9, "resetsAt": week}
        self.assertEqual(account(plan(week=2.0, resets=week, models={"Fable": fable})),
                         "c.liu0309 active (week 2%, Fable 3%)")
        # A reading without it, or from before Relay read them, reads as before.
        self.assertEqual(account(plan(week=2.0, models={})), "c.liu0309 active (week 2%)")
        self.assertEqual(account(plan(week=2.0)), "c.liu0309 active (week 2%)")
        # Each one the reading has, by name, as the panel lists them; one that has reset since is unknown, as the week.
        both = {"Sonnet only": {"usedPercentage": 7.0, "resetsAt": week}, "Fable": fable}
        self.assertEqual(account(plan(week=86.0, models=both)), "c.liu0309 active (week 86%, Fable 3%, Sonnet only 7%)")
        gone = {"Fable": {"usedPercentage": 85.0, "resetsAt": NOW - 1}}
        self.assertEqual(account(plan(week=None, models=gone)), "c.liu0309 active (week ?, Fable ?)")
        # Only the active account's: another's Fable is the panel's to show.
        self.assertEqual(account(plan(week=2.0), plan("b", "Work", current=False, models={"Fable": fable})),
                         "c.liu0309 active (week 2%)")

    def test_a_problem_shows_in_the_panels_words_red_or_amber(self):
        snap = snapshot(answering=False, transfer={"id": "tr_1", "target": "b", "phase": "started", "reason": "button",
                                                   "relaunch": False},
                        folders=(folder("gleam", "blocked", BLOCKED),
                                 folder("relay", "error", "Remote Control exited."), folder("pathlete", "starting")),
                        plans=(plan(), plan("b", "Work", current=False, signed_in=False, status="signed_out"),
                               plan("c", "Spare", current=False, status="limited", week=100.0, resets=NOW + 600),
                               plan("d", "Old", current=False, expires=NOW + 2.5 * 86400),
                               plan("e", "Later", current=False, expires=NOW + 5 * 86400),
                               plan("f", "Gone", current=False, expires=NOW - 1)))
        problems = [(part, tone) for part, tone in watch.header(snap) if tone in ("red", "amber")]
        self.assertEqual(problems, [("Relay Host not answering", "red"), ("A move to Work is under way", "amber"),
                                    ("gleam: Blocked", "amber"), ("relay: Error", "amber"),
                                    ("Work: Signed out", "amber"), ("Spare: Limited", "amber"),
                                    ("Old: Sign-in expires in 2 days", "amber"), ("Gone: Sign-in expired", "amber")])

    def test_everything_starting_again_says_why_as_the_panel_does(self):
        def said(reason, relaunch=True):
            transfer = {"id": "tr_2", "target": "a", "phase": "started", "reason": reason, "relaunch": relaunch}
            return [part for part, tone in watch.header(snapshot(transfer=transfer)) if tone == "amber"]
        self.assertEqual(said("update"), ["Claude Code is starting everything again for its update"])
        self.assertEqual(said("settings"), ["Relay is starting the folders again for a settings change"])
        self.assertEqual(said("restart"), ["Relay is starting everything again"])
        self.assertEqual(said("button", relaunch=False), ["A move to c.liu0309 is under way"])

    def test_records_that_cant_be_read_say_so_in_red(self):
        snap = watch.Snapshot(now=NOW, unreadable="Relay Host hasn't run on this Mac yet")
        self.assertEqual([(part, tone) for part, tone in watch.header(snap) if part.strip(" ·")],
                         [("Relay", "bold"), ("Relay Host hasn't run on this Mac yet", "red")])

    def test_problems_come_first_so_a_narrow_terminal_still_shows_them(self):
        snap = snapshot(answering=False)
        line = watch.fit(watch.header(snap), 40)
        self.assertEqual(text(line), "Relay · Relay Host not answering · c.li…")
        self.assertEqual(text(watch.fit(watch.header(snapshot()), 200)), text(watch.header(snapshot())))


LOG = ("2026-11-28 12:45:23,138 INFO relay.host transfer tr_41e64d1fc441: to c, 1 sessions\n"
       "2026-11-28 12:46:01,002 WARNING relay.host the server for gleam refused a chat: its settings file changed "
       "after it started\n"
       "2026-11-28 12:47:10,500 INFO relay.host [python3 -m Host resume] stopped " + FIRST + "'s program for a stop, "
       "so it rests as parked\n"
       "2026-11-28 12:48:00,000 ERROR relay.host loop: a step failed; it runs again next time\n"
       "Traceback (most recent call last):\n"
       "  File \"/Users/charles/Developer/relay/Host/daemon.py\", line 1, in tick\n"
       "ValueError: boom\n"
       "2026-11-28 12:49:00,000 INFO relay.host ingest: 0b5e1f2a-1111-4222-8333-444455556666 ended (other) while its "
       "server still runs\n")
LONG_TITLE = "Fix the lesson list so the very long title runs past forty characters"


class LogTests(unittest.TestCase):
    def test_each_line_shows_its_time_and_what_happened_without_the_loggers_prefix(self):
        lines = watch.recent(LOG, {})
        self.assertEqual(lines[0], watch.LogLine("12:45", "transfer tr_41e64d1fc441: to c, 1 sessions", None))
        self.assertEqual([line.time for line in lines], ["12:45", "12:46", "12:47", "12:48", "12:49"])
        self.assertFalse(any("relay.host" in line.text or "INFO" in line.text for line in lines))

    def test_a_chat_id_reads_as_its_title_quoted_and_cut_and_an_unknown_one_as_its_short_id(self):
        lines = watch.recent(LOG, {FIRST: LONG_TITLE})
        self.assertEqual(lines[2].text, '[python3 -m Host resume] stopped "Fix the lesson list so the very long '
                                        'ti…"\'s program for a stop, so it rests as parked')
        self.assertEqual(lines[4].text, "ingest: 0b5e1f2a ended (other) while its server still runs")

    def test_warnings_are_amber_errors_red_and_a_traceback_stays_out(self):
        lines = watch.recent(LOG, {})
        self.assertEqual([line.tone for line in lines], [None, "amber", None, "red", None])
        self.assertFalse(any("Traceback" in line.text or "boom" in line.text for line in lines))

    def test_only_the_last_eight(self):
        many = "".join(f"2026-11-28 13:{minute:02d}:00,000 INFO relay.host step {minute}\n" for minute in range(20))
        self.assertEqual([line.text for line in watch.recent(many, {})], [f"step {m}" for m in range(12, 20)])

    def test_host_log_is_read_from_its_end(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        log = tmp / "host.log"
        self.assertEqual(watch.log_tail(log), "")  # no log yet
        with open(log, "w") as stream:
            for n in range(50000):
                stream.write(f"2026-11-28 13:00:00,000 INFO relay.host step {n}\n")
        tail = watch.log_tail(log)
        self.assertLess(len(tail), log.stat().st_size // 10)
        self.assertEqual([line.text for line in watch.recent(tail, {})], [f"step {n}" for n in range(49992, 50000)])


class OpeningTests(unittest.TestCase):
    def setUp(self):
        self.chats = tuple(listed(row(FIRST, updated=NOW - 5),
                                  row(SECOND, remote="window", title="Fix the build", updated=NOW - 10),
                                  row(THIRD, remote="window", title=None, updated=NOW - 20),
                                  row("0b5e1f2a-1111-4222-8333-444455556666", remote="window", title=None,
                                      updated=NOW - 30)))
        self.folders = tuple(watch.folder_rows(SERVED, {"relay": {"state": "serving"}}, WINDOWS))
        self.snap = snapshot(chats=self.chats, folders=self.folders)

    def test_the_list_is_the_chats_then_the_folders(self):
        self.assertEqual(watch.keys(self.snap), [f"chat:{FIRST}", f"chat:{SECOND}", f"chat:{THIRD}",
                                                 "chat:0b5e1f2a-1111-4222-8333-444455556666", "folder:relay",
                                                 "folder:gleam"])

    def test_arrows_step_through_the_lists_items_in_its_order_each_shown_by_its_window(self):
        lives, start, note = watch.opening(self.snap, f"chat:{SECOND}")
        self.assertEqual(lives, [watch.Live(f"chat:{FIRST}", "@1", 'relay server (for "Run ls with Bash, write ok")'),
                                 watch.Live(f"chat:{SECOND}", "@5", "Fix the build"),
                                 watch.Live("folder:relay", "@1", "relay server"),
                                 watch.Live("folder:gleam", "@2", "gleam server")])  # a chat with no window is skipped
        self.assertEqual((start, note), (1, None))

    def test_a_chat_in_claude_ai_says_so_first_then_shows_its_folders_server(self):
        lives, start, note = watch.opening(self.snap, f"chat:{FIRST}")
        self.assertEqual((lives[start].window, note),
                         ("@1", "This chat runs inside the relay server; its full screen is in Claude's apps."))

    def test_a_chat_with_no_window_says_so_and_opens_nothing(self):
        lives, start, note = watch.opening(self.snap, f"chat:{THIRD}")
        self.assertIsNone(start)
        self.assertEqual(note, "This chat has no screen to watch: its window has closed.")
        self.assertEqual(watch.opening(self.snap, "folder:gone")[1:], (None, None))  # gone from the list meanwhile

    def test_an_untitled_chat_window_is_named_by_its_short_id(self):
        windows = dict(WINDOWS, **{THIRD: ("@6", False)})
        chats = tuple(listed(row(THIRD, remote="window", title=None), windows=windows))
        lives, start, _ = watch.opening(snapshot(chats=chats, folders=()), f"chat:{THIRD}")
        self.assertEqual(lives[start], watch.Live(f"chat:{THIRD}", "@6", "untitled chat 7f3c9a1e"))


class ScreenTests(unittest.TestCase):
    def setUp(self):
        chats = listed(row(FIRST, state="running", updated=NOW - 12, last_activity=NOW - 12),
                       row(SECOND, remote="window", title="Fix the build", state="parked", updated=NOW - 600))
        folders = watch.folder_rows(SERVED, {"relay": {"state": "serving"},
                                             "gleam": {"state": "blocked", "detail": BLOCKED}}, WINDOWS)
        self.snap = snapshot(chats=tuple(chats), folders=tuple(folders),
                             log=(watch.LogLine("12:45", "transfer tr_1: to c, 1 sessions", None),
                                  watch.LogLine("12:46", "the server for gleam exited", "amber")))

    def test_the_screen_top_to_bottom(self):
        lines = [text(line.parts) for line in watch.screen(self.snap, f"chat:{FIRST}", 120, 24)]
        self.assertEqual(len(lines), 24)
        self.assertEqual(lines[:2], ["Relay · gleam: Blocked · c.liu0309 active (week 0%) · Claude Code 2.1.332 · "
                                     "1 of 2 folders serving", ""])
        self.assertEqual(lines[2], "Chats · live, or active in the last hour")
        self.assertTrue(lines[3].startswith("› ● working    relay  Run ls with Bash, write ok"))
        self.assertTrue(lines[3].endswith("in claude.ai   12s"))
        self.assertTrue(lines[4].startswith("  ● parked     relay  Fix the build"))
        self.assertEqual(lines[5:7], ["", "Folders"])
        self.assertEqual(lines[7], "  ● serving    relay")
        self.assertTrue(lines[8].startswith("  ● blocked    gleam  The Claude app on the mini serves gleam."))
        self.assertEqual(lines[9:13], ["", "Recent activity", "  12:45  transfer tr_1: to c, 1 sessions",
                                       "  12:46  the server for gleam exited"])
        self.assertEqual(lines[13:], [""] * 10 + ["↑↓ choose · Enter watch live · q quit"])

    def test_the_selected_row_is_marked(self):
        lines = watch.screen(self.snap, "folder:gleam", 120, 24)
        (selected,) = [line for line in lines if line.selected]
        self.assertTrue(text(selected.parts).startswith("› ● blocked    gleam  The Claude app"))

    def test_a_note_shows_just_above_the_footer(self):
        lines = watch.screen(self.snap, None, 120, 24, note="This chat runs inside the relay server.")
        self.assertEqual(text(lines[-2].parts), "This chat runs inside the relay server.")

    def test_a_short_terminal_scrolls_the_list_to_keep_the_choice_in_view(self):
        rows = [row(f"7f3c9a1e-0000-4000-8000-{n:012d}", title=f"Chat {n}", updated=NOW - n, last_activity=NOW - n)
                for n in range(1, 21)]
        snap = snapshot(chats=tuple(listed(*rows)), folders=(folder("relay"),), log=self.snap.log)
        lines = [text(line.parts) for line in watch.screen(snap, "chat:7f3c9a1e-0000-4000-8000-000000000018", 100, 12)]
        self.assertEqual(len(lines), 12)
        self.assertTrue(lines[0].startswith("Relay · "))
        self.assertEqual(lines[-1], "↑↓ choose · Enter watch live · q quit")
        self.assertTrue(any(line.startswith("› ● idle") and "Chat 18" in line for line in lines))
        self.assertFalse(any("Recent activity" in line for line in lines))  # the list comes first

    def test_empty_lists_say_so(self):
        lines = [text(line.parts) for line in watch.screen(snapshot(chats=(), folders=(), log=()), None, 100, 20)]
        self.assertIn("  No chat is live or was active in the last hour.", lines)
        self.assertIn("  Relay serves no folders yet.", lines)
        self.assertIn("  Nothing in host.log yet.", lines)


class Refusing(BaseHTTPRequestHandler):
    """Relay Host's API as a request with no token finds it: refused."""

    def do_GET(self):
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def answering_host(test) -> int:
    """A stand-in for Relay Host's API on a port of its own, for the test's length. Its port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Refusing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_address[1]


def seed(cfg) -> None:
    """Relay Host's records as the daemon keeps them: plan a current and signed in at 7% of its week, Claude Code
    2.1.332, relay served and serving, a move to plan b under way, a running chat in relay's server, a chat window
    parked two hours ago, an archived chat, and host.log."""
    db = HostDB(cfg.db_path)
    now = time.time()
    auth = {"loggedIn": True, "authMethod": "claude.ai", "email": "c.liu0309@gmail.com", "subscriptionType": "max",
            "checkedAt": now}
    usage = {"fiveHour": {"usedPercentage": 3.0, "resetsAt": now + 3600},
             "sevenDay": {"usedPercentage": 7.9, "resetsAt": now + 86400}, "observedAt": now}
    db.upsert("plans", {"id": "a", "label": "c.liu0309", "priority": 0, "config": str(cfg.plan_dir("a")),
                        "usage": usage, "status": "ok", "auth": auth})
    db.upsert("plans", {"id": "b", "label": "Work", "priority": 1, "config": str(cfg.plan_dir("b")), "usage": None,
                        "status": "ok", "auth": auth})
    db.set_setting("current_plan", "a")
    db.set_setting("claude_version", "2.1.332")
    folder = cfg.test_tmp / "projects" / "relay"
    folder.mkdir(parents=True)
    with db.transaction() as conn:
        conn.execute("INSERT INTO folders(name, path, spawn, added, window) VALUES (?, ?, ?, ?, ?)",
                     ("relay", str(folder), "same-dir", now, "rc-relay-3f9a1b"))
    for state in ("starting", "serving"):
        db.add_event(None, "folder.state", {"folder": {"name": "relay", "path": str(folder), "spawn": "same-dir",
                                                       "state": state, "url": None, "detail": ""}})
    db.upsert("transfers", {"id": "tr_41e64d1fc441", "target": "b", "phase": "started", "started": now,
                            "data": {"reason": "button"}})
    db.upsert("sessions", {"id": FIRST, "plan": "a", "cwd": str(folder), "title": "Run ls with Bash, write ok",
                           "state": "running", "created": now - 60, "updated": now - 12, "last_activity": now - 12,
                           "remote": "server"})
    db.upsert("sessions", {"id": SECOND, "plan": "a", "cwd": str(folder), "title": "Old work", "state": "parked",
                           "created": now - 9000, "updated": now - 7200, "remote": "window"})
    db.upsert("sessions", {"id": THIRD, "plan": "a", "cwd": str(folder), "title": "Archived", "state": "idle",
                           "created": now - 60, "updated": now - 60, "remote": "server", "archived": 1})
    db.close()
    (cfg.logs / "host.log").write_text(f"2026-11-28 12:45:23,138 INFO relay.host ingest: {SECOND} ended (other), so "
                                       "it rests as parked\n")


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        seed(self.cfg)
        tmux = HostTmux(self.cfg)
        tmux.ensure_server()
        tmux.start("rc-relay-3f9a1b", [sys.executable, "-c", "import time; time.sleep(60)"], self.cfg.test_tmp)

    def test_reads_relay_hosts_records_as_the_panel_would_show_them(self):
        snap = watch.Source(self.cfg, answers=lambda cfg: True).read()
        self.assertEqual(text(watch.header(snap)), "Relay · A move to Work is under way · c.liu0309 active "
                                                   "(week 7%) · Claude Code 2.1.332 · 1 folder serving")
        (chat,) = snap.chats  # not the archived one, nor the one parked two hours ago
        self.assertEqual((chat.id, chat.state, chat.in_apps, chat.server), (FIRST, "working", True, "relay"))
        self.assertEqual(chat.window, HostTmux(self.cfg).window("rc-relay-3f9a1b"))
        self.assertEqual([(f.name, f.state) for f in snap.folders], [("relay", "serving")])
        self.assertEqual(snap.log, (watch.LogLine("12:45", 'ingest: "Old work" ended (other), so it rests as parked',
                                                  None),))

    def test_never_writes_relay_hosts_records_nor_takes_its_lock(self):
        store = self.cfg.db_path
        before = (store.read_bytes(), store.stat().st_mtime_ns)
        source = watch.Source(self.cfg, answers=lambda cfg: True)
        for _ in range(3):
            source.read()
        with self.assertRaises(sqlite3.OperationalError):
            source.db.conn().execute("DELETE FROM sessions")
        source.close()
        self.assertEqual((store.read_bytes(), store.stat().st_mtime_ns), before)
        self.assertFalse(self.cfg.lock_path.exists())  # Relay's host lock, host/sessions.lock
        self.assertFalse((self.cfg.host / "daemon.lock").exists())
        self.assertEqual(HostDB(self.cfg.db_path).get("sessions", FIRST)["state"], "running")

    def test_a_question_in_a_transcript_that_hasnt_changed_is_read_once(self):
        transcript = self.cfg.test_tmp / "chat.jsonl"
        host_fakes.begin_turn(transcript, "Look into it")
        host_fakes.call_tool(transcript, "AskUserQuestion")
        HostDB(self.cfg.db_path).upsert("sessions", {"id": FIRST, "transcript": str(transcript)})
        source = watch.Source(self.cfg, answers=lambda cfg: True)
        with mock.patch.object(watch, "waits_for_charles", wraps=watch.waits_for_charles) as read:
            self.assertEqual(source.read().chats[0].state, "needs you")
            self.assertEqual(source.read().chats[0].state, "needs you")
            self.assertEqual(read.call_count, 1)
            host_fakes._write_turn(transcript, [{"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_AskUserQuestion", "content": "Yes"}]}}])
            self.assertEqual(source.read().chats[0].state, "working")  # answered
            self.assertEqual(read.call_count, 2)

    def test_a_live_chats_background_work_is_read_on_from_where_the_last_read_stopped(self):
        transcript = self.cfg.test_tmp / "chat.jsonl"
        for agent in ("a71a32e2b6", "a9c4e1f00d"):
            host_fakes.run_in_background(transcript, agent, agent=True)
        db = HostDB(self.cfg.db_path)
        self.addCleanup(db.close)
        db.upsert("sessions", {"id": FIRST, "state": "idle", "transcript": str(transcript),
                               "last_start": time.time() - 3600})
        source = watch.Source(self.cfg, answers=lambda cfg: True)
        with mock.patch.object(transcripts, "json", wraps=json) as parsing:
            self.assertEqual(source.read().chats[0].agents, 2)
            first = parsing.loads.call_count
            host_fakes.background_done(transcript, "a71a32e2b6")
            self.assertEqual(source.read().chats[0].agents, 1)
            self.assertEqual(parsing.loads.call_count - first, 1)  # the one line written since
            # Its program started again, at a SessionStart: what the last one ran ended with it. Read from the top.
            db.upsert("sessions", {"id": FIRST, "last_start": time.time() + 5})
            self.assertEqual(source.read().chats[0].agents, 0)
            self.assertEqual(parsing.loads.call_count - first, 1 + 5)

    def test_a_host_that_never_ran_says_so_and_nothing_is_made(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = HostConfig(tmp / "root", socket=self.cfg.socket + "-none")
        snap = watch.Source(cfg, answers=lambda cfg: False).read()
        self.assertEqual(snap.unreadable, "Relay Host hasn't run on this Mac yet")
        self.assertEqual(text(watch.header(snap)), "Relay · Relay Host not answering · Relay Host hasn't run "
                                                   "on this Mac yet")
        self.assertFalse((tmp / "root").exists())

    def test_relay_host_answers_when_its_api_answers_a_request_with_no_token(self):
        port = answering_host(self)
        self.assertTrue(watch.host_answers(HostConfig(self.cfg.root, socket="x", api_port=port)))
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))  # a port nothing listens on
            closed = taken.getsockname()[1]
        self.assertFalse(watch.host_answers(HostConfig(self.cfg.root, socket="x", api_port=closed)))

    def test_a_host_that_takes_the_request_but_never_answers_holds_the_screen_up_a_moment_at_most(self):
        with socket.socket() as mute:
            mute.bind(("127.0.0.1", 0))
            mute.listen(1)  # the connection is made, and nothing ever answers it
            started = time.monotonic()
            self.assertFalse(watch.host_answers(HostConfig(self.cfg.root, socket="x", api_port=mute.getsockname()[1])))
            self.assertLess(time.monotonic() - started, 0.6)  # keys wait no longer than this


ESCAPES = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Za-z]|[=>78DEHMNOZc])")


class Terminal:
    """A terminal of the test's own, `rows` by `cols`, running argv, as Terminal on the mini runs a command: what it
    shows is read back as text, and keys are typed into it."""

    def __init__(self, test, argv, rows, cols, env=None, cwd=None):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:  # the child: its terminal sized before the program starts
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                if cwd:
                    os.chdir(cwd)
                os.execvpe(argv[0], argv, env or os.environ)
            finally:
                os._exit(127)
        self.output = b""
        self.status = None
        test.addCleanup(self.close)

    def read(self, seconds: float = 0.2) -> str:
        """What it has shown so far, as text with its escape sequences taken out."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.fd], [], [], 0.05)
            if ready:
                try:
                    self.output += os.read(self.fd, 65536)
                except OSError:
                    break
        return ESCAPES.sub(b"", self.output).decode("utf-8", "replace")

    def until(self, *texts, timeout: float = 10.0, after: int = 0) -> str:
        """What it shows once every one of texts has appeared since `after` (a length of what it had shown)."""
        deadline = time.monotonic() + timeout
        shown = self.read(0)
        while not all(part in shown[after:] for part in texts):
            if time.monotonic() > deadline:
                raise AssertionError(f"never showed {texts!r}; showed: {shown[after:][-3000:]!r}")
            shown = self.read(0.1)
        return shown

    def type(self, keys: bytes) -> None:
        os.write(self.fd, keys)

    def wait(self, timeout: float = 10.0):
        """Its program's exit status, once it has ended, or None if it hasn't by then."""
        deadline = time.monotonic() + timeout
        while self.status is None and time.monotonic() < deadline:
            self.read(0.05)
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = os.waitstatus_to_exitcode(status)
        return self.status

    def close(self) -> None:
        if self.status is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            self.status = -9
        try:
            os.close(self.fd)
        except OSError:
            pass


def tmux(cfg, *args) -> str:
    """tmux's answer on the test's own server, as text."""
    return subprocess.run([cfg.tmux_bin, "-L", cfg.socket, *args], capture_output=True, text=True,
                          timeout=15).stdout.strip()


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class WatchingTests(unittest.TestCase):
    """Watching one thing live, on a real tmux server of the test's own, set up as Relay's is: session relay at 200 by
    50, a window for relay's server and one for a chat."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.relay = HostTmux(self.cfg)
        self.relay.ensure_server()
        self.relay.start("rc-relay-3f9a1b", [sys.executable, "-c", "import time; time.sleep(120)"], self.cfg.test_tmp)
        self.typed = self.cfg.test_tmp / "typed"
        reads = f"import sys; key = sys.stdin.read(1); open({str(self.typed)!r}, 'w').write(key)"  # what reaches it
        self.relay.start(FIRST, [sys.executable, "-c", reads], self.cfg.test_tmp)
        self.lives = [watch.Live(f"chat:{FIRST}", self.relay.window(FIRST), "Fix the build"),
                      watch.Live("folder:relay", self.relay.window("rc-relay-3f9a1b"), "relay server")]
        self.current = tmux(self.cfg, "display", "-p", "-t", "=relay:", "#{window_id}")
        self.root_keys = tmux(self.cfg, "list-keys", "-T", "root")
        self.base = f"relay-watch-{os.getpid()}"

    def sizes(self) -> set:
        return set(tmux(self.cfg, "list-windows", "-t", "=relay", "-F", "#{window_width}x#{window_height}").split())

    def test_each_item_gets_a_session_grouped_with_relays_with_its_key_table_and_status_line(self):
        watching = watch.Watching(self.cfg, self.lives, start=1)
        self.addCleanup(watching.close)
        self.assertEqual(watching.open(), f"{self.base}-1")
        for n, live in enumerate(self.lives):
            name = f"{self.base}-{n}"
            self.assertEqual(tmux(self.cfg, "display", "-p", "-t", f"={name}:", "#{session_group} #{window_id}"),
                             f"relay {live.window}")
            self.assertEqual(tmux(self.cfg, "show-options", "-v", "-t", f"={name}:", "key-table"), name)
            keys = {" ".join(line.split()[3:]) for line in tmux(self.cfg, "list-keys", "-T", name).splitlines()}
            other = f"={self.base}-{1 - n}"
            self.assertEqual(keys, {"q detach-client", "Escape detach-client", "C-c detach-client", "d detach-client",
                                    f"Left switch-client -t {other}", f"Right switch-client -t {other}"})
            self.assertEqual(tmux(self.cfg, "show-options", "-v", "-t", f"={name}:", "status-left"),
                             f"Watching: {live.label} · ← → other chats and folders · q or Esc back to the list")
            self.assertIn("make this window bigger to see the whole screen",
                          tmux(self.cfg, "show-options", "-v", "-t", f"={name}:", "status-right"))
            self.assertEqual(tmux(self.cfg, "show-options", "-v", "-t", f"={name}:", "prefix"), "None")
        self.assertEqual(tmux(self.cfg, "display", "-p", "-t", "=relay:", "#{window_id}"), self.current)
        self.assertEqual(tmux(self.cfg, "show-options", "-v", "-t", "=relay:", "key-table"), "")  # none of its own
        self.assertEqual(tmux(self.cfg, "show-options", "-gv", "key-table"), "root")
        self.assertEqual(tmux(self.cfg, "list-keys", "-T", "root"), self.root_keys)  # nothing bound for everyone

    def many_lives(self, count, label="x" * 400):
        return [watch.Live(f"chat:{n}", self.lives[0].window, f"{n:03d} {label}") for n in range(count)]

    def test_forty_items_with_long_labels_open_each_with_its_keys_and_the_arrows_step_through_all_of_them(self):
        lives = self.many_lives(40)
        watching = watch.Watching(self.cfg, lives, start=0)
        self.addCleanup(watching.close)
        watching.open()
        for n in range(40):
            name = f"{self.base}-{n}"
            self.assertEqual(tmux(self.cfg, "show-options", "-v", "-t", f"={name}:", "key-table"), name)
            self.assertIn("make this window bigger", tmux(self.cfg, "show-options", "-v", "-t", f"={name}:",
                                                          "status-right"))
            self.assertTrue(tmux(self.cfg, "show-options", "-v", "-t", f"={name}:", "status-left")
                            .startswith(f"Watching: {n:03d} xxx"))
            keys = {" ".join(line.split()[3:]) for line in tmux(self.cfg, "list-keys", "-T", name).splitlines()}
            self.assertEqual(keys, {"q detach-client", "Escape detach-client", "C-c detach-client",
                                    "d detach-client", f"Left switch-client -t ={self.base}-{(n - 1) % 40}",
                                    f"Right switch-client -t ={self.base}-{(n + 1) % 40}"})
        client = Terminal(self, watching.attach_argv(), rows=30, cols=100,
                          env=dict(os.environ, TERM="xterm-256color", LANG="en_US.UTF-8"))
        client.until("Watching: 000 xxx")

        def where():
            return tmux(self.cfg, "list-clients", "-F", "#{client_session}", "-f", "#{!=:#{client_control_mode},1}")

        client.read(0.3)
        for n in range(1, 41):  # all the way round, to the first again
            client.type(b"\x1b[C")
            host_fakes.wait_until(lambda: where() == f"{self.base}-{n % 40}", message=f"→ stopped at {where()}")
            client.read(0.1)
        for n in range(39, -1, -1):  # and back, wrapping at the first
            client.type(b"\x1b[D")
            host_fakes.wait_until(lambda: where() == f"{self.base}-{n}", message=f"← stopped at {where()}")
            client.read(0.1)
        watching.close()
        self.assertEqual(tmux(self.cfg, "list-sessions", "-F", "#{session_name}"), "relay")

    def test_no_single_tmux_call_is_over_4_kb_whatever_the_number_of_items_or_the_length_of_a_label(self):
        worst = "#%é" * 100 + "界" * 400  # as long as a label can be, in what tmux's reading doubles
        watching = watch.Watching(self.cfg, self.many_lives(100, worst), start=0)
        calls = []
        real = watching._tmux

        def seen(*args):
            calls.append(sum(len(word.encode()) + 1 for word in args))
            return real(*args)
        self.addCleanup(watching.close)
        with mock.patch.object(watching, "_tmux", side_effect=seen):
            watching.open()
        self.assertGreater(len(calls), 100)
        self.assertLess(max(calls), 4096, calls)

    def test_an_item_whose_call_fails_fails_the_open_in_tmuxs_words_and_leaves_nothing(self):
        watching = watch.Watching(self.cfg, self.many_lives(5, "y"), start=0)
        real = watching._tmux

        def refusing(*args):
            if args[:1] == ("new-session",) and args[3] == f"{self.base}-3":
                return real("select-window", "-t", "=nowhere:")  # tmux's own refusal
            return real(*args)
        with mock.patch.object(watching, "_tmux", side_effect=refusing):
            with self.assertRaisesRegex(watch.WatchError, "tmux couldn't open it: .*nowhere"):
                watching.open()
        self.assertEqual(tmux(self.cfg, "list-sessions", "-F", "#{session_name}"), "relay")
        for n in range(5):
            self.assertEqual(tmux(self.cfg, "list-keys", "-T", f"{self.base}-{n}"), "")

    def test_relays_windows_are_found_whatever_the_locale(self):
        with mock.patch.dict(os.environ, LANG="C", LC_ALL="C"):  # where tmux prints a tab as _
            windows = watch.tmux_windows(self.cfg)
        self.assertEqual(windows["rc-relay-3f9a1b"], (self.lives[1].window, False))
        self.assertEqual(windows[FIRST], (self.lives[0].window, False))

    def test_a_terminal_that_isnt_utf8_gets_a_plain_bottom_line(self):
        watching = watch.Watching(self.cfg, self.lives, start=0, plain=True)
        self.addCleanup(watching.close)
        watching.open()
        self.assertEqual(tmux(self.cfg, "show-options", "-v", "-t", f"={self.base}-0:", "status-left"),
                         "Watching: Fix the build - <- -> other chats and folders - q or Esc back to the list")

    def test_a_title_that_tmux_would_read_as_a_format_shows_as_it_is(self):
        live = watch.Live("chat:x", self.relay.window(FIRST), "Fix #12 at 100% #{session_name} #[bold]")
        watching = watch.Watching(self.cfg, [live], start=0)
        self.addCleanup(watching.close)
        watching.open()
        client = Terminal(self, watching.attach_argv(), rows=30, cols=150,
                          env=dict(os.environ, TERM="xterm-256color", LANG="en_US.UTF-8"))
        client.until("Watching: Fix #12 at 100% #{session_name} #[bold] · ← → other chats and folders")

    def test_closing_ends_the_watch_sessions_and_their_keys_and_leaves_relays_windows(self):
        windows = tmux(self.cfg, "list-windows", "-t", "=relay", "-F", "#{window_id} #{window_name}")
        watching = watch.Watching(self.cfg, self.lives, start=0)
        watching.open()
        watching.close()
        self.assertEqual(tmux(self.cfg, "list-sessions", "-F", "#{session_name}"), "relay")
        self.assertEqual(tmux(self.cfg, "list-windows", "-t", "=relay", "-F", "#{window_id} #{window_name}"), windows)
        self.assertEqual(tmux(self.cfg, "list-keys", "-T", f"{self.base}-0"), "")
        self.assertEqual(tmux(self.cfg, "list-clients"), "")  # nothing of the watch's stays attached
        self.assertEqual(tmux(self.cfg, "display", "-p", "-t", "=relay:", "#{window_id}"), self.current)

    def test_a_read_only_client_leaves_relays_windows_their_size_and_steps_with_the_arrows(self):
        watching = watch.Watching(self.cfg, self.lives, start=0)
        self.addCleanup(watching.close)
        watching.open()
        client = Terminal(self, watching.attach_argv(), rows=30, cols=100,
                          env=dict(os.environ, TERM="xterm-256color", LANG="en_US.UTF-8"))
        client.until("Watching: Fix the build")

        def where():
            return tmux(self.cfg, "list-clients", "-F", "#{client_session} #{client_readonly} #{window_id}",
                        "-f", "#{!=:#{client_control_mode},1}")

        self.assertEqual(where(), f"{self.base}-0 1 {self.lives[0].window}")
        self.assertEqual(self.sizes(), {"200x50"})  # a terminal of 100 by 30 is watching
        client.type(b"x\r")  # read-only: nothing reaches the chat
        client.read(0.3)  # keys that come all at once are a paste to tmux, which runs no binding for them
        client.type(b"\x1b[C")  # →
        host_fakes.wait_until(lambda: where() == f"{self.base}-1 1 {self.lives[1].window}",
                              message=f"→ didn't step to the server: {where()}")
        client.type(b"\x1b[D")  # ←
        host_fakes.wait_until(lambda: where() == f"{self.base}-0 1 {self.lives[0].window}",
                              message=f"← didn't step back to the chat: {where()}")
        self.assertEqual(self.sizes(), {"200x50"})
        client.type(b"q")
        self.assertEqual(client.wait(), 0)
        self.assertFalse(self.typed.exists())
        self.assertEqual(tmux(self.cfg, "display", "-p", "-t", "=relay:", "#{window_id}"), self.current)

    def test_a_watch_run_in_a_window_of_relays_own_tmux_still_watches(self):
        script = self.cfg.test_tmp / "watch_from_a_window.py"
        script.write_text(textwrap.dedent(f"""\
            import sys
            sys.path.insert(0, {str(ROOT)!r})
            from Host import watch
            from Host.config import HostConfig
            cfg = HostConfig({str(self.cfg.root)!r}, socket={self.cfg.socket!r}, tmux_bin={self.cfg.tmux_bin!r})
            watching = watch.Watching(cfg, [watch.Live("folder:relay", {self.lives[1].window!r}, "relay server")], 0)
            watching.open()
            print("the watch ended", watching.attach(), flush=True)
            watching.close()
            import time
            time.sleep(60)
            """))
        self.relay.start("shell", [sys.executable, str(script)], self.cfg.test_tmp)  # tmux sets $TMUX there
        host_fakes.wait_until(lambda: "1" in tmux(self.cfg, "list-clients", "-F", "#{client_readonly}").split(),
                              message="a watch run in Relay's own tmux never watched")
        session = tmux(self.cfg, "list-clients", "-F", "#{client_session}", "-f", "#{client_readonly}")
        tmux(self.cfg, "detach-client", "-s", "=" + session)
        host_fakes.wait_until(lambda: "the watch ended None" in self.relay.capture("shell", lines=0),  # as q ends it
                              message="the watch never came back from tmux")

    def assert_nothing_of_the_watchs(self, watching):
        self.assertEqual(tmux(self.cfg, "list-sessions", "-F", "#{session_name}"), "relay")
        for n in range(len(self.lives)):
            self.assertEqual(tmux(self.cfg, "list-keys", "-T", f"{self.base}-{n}"), "")
        self.assertEqual(tmux(self.cfg, "list-clients"), "")  # the control client went with them
        self.assertIsNone(watching.anchor)
        self.assertEqual(tmux(self.cfg, "display", "-p", "-t", "=relay:", "#{window_id}"), self.current)

    def failing_once_open(self, watching, error):
        """Watching's tmux, raising `error` once the sessions exist and the control client is attaching, as a tmux
        that hangs, a tmux gone, or a signal (SystemExit, from _leave) would."""
        real = watching._tmux

        def tmux_then_error(*args):
            if args[0] == "list-clients":
                raise error
            return real(*args)
        return mock.patch.object(watching, "_tmux", side_effect=tmux_then_error)

    def test_a_failure_or_a_signal_while_opening_leaves_nothing_of_the_watchs(self):
        for error in (subprocess.TimeoutExpired(["tmux"], 15), OSError("tmux is gone"), SystemExit(0)):
            with self.subTest(error=type(error).__name__):
                watching = watch.Watching(self.cfg, self.lives, start=0)
                with self.failing_once_open(watching, error), self.assertRaises(type(error)):
                    watching.open()
                self.assert_nothing_of_the_watchs(watching)

    def test_live_says_why_the_view_didnt_open_or_stopped_and_leaves_nothing_of_the_watchs(self):
        watching = watch.Watching(self.cfg, self.lives, start=0)
        left = []
        with self.failing_once_open(watching, OSError("tmux is gone")):
            self.assertEqual(watch.live(watching, lambda: left.append(True)), "tmux couldn't open it: tmux is gone")
        self.assertEqual(left, [])  # the list kept the terminal
        self.assert_nothing_of_the_watchs(watching)
        watching = watch.Watching(self.cfg, self.lives, start=0)
        real_open = watching.open

        def open_then_lose_the_session():
            session = real_open()
            tmux(self.cfg, "kill-session", "-t", "=" + session)  # killed by someone else before the client attached
            return session
        with mock.patch.object(watching, "open", side_effect=open_then_lose_the_session):
            said = watch.live(watching, lambda: left.append(True))
        self.assertEqual(said, f"tmux stopped showing it: can't find session: {self.base}-0")
        self.assertEqual(left, [True])
        self.assert_nothing_of_the_watchs(watching)

    def test_a_watch_never_starts_relays_tmux_server(self):
        cfg = HostConfig(self.cfg.root, socket=self.cfg.socket + "-none", tmux_bin=self.cfg.tmux_bin)
        self.addCleanup(tmux, cfg, "kill-server")
        server = Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}" / cfg.socket
        with self.assertRaises(watch.WatchError) as refused:
            watch.Watching(cfg, self.lives, start=0).open()
        self.assertEqual(str(refused.exception), "Relay's tmux server isn't running, so there's nothing to watch.")
        self.assertFalse(server.exists())  # no tmux server was started there, for however short a time

    def test_a_signal_while_closing_waits_till_everything_is_closed(self):
        watching = watch.Watching(self.cfg, self.lives, start=0)
        watching.open()
        before = signal.signal(signal.SIGTERM, watch._leave)
        self.addCleanup(signal.signal, signal.SIGTERM, before)
        real_end = watching._end

        def end_then_signal(name):
            real_end(name)
            if name.endswith("-0"):
                os.kill(os.getpid(), signal.SIGTERM)  # a second signal, as Terminal closing its window sends
        with mock.patch.object(watching, "_end", side_effect=end_then_signal), self.assertRaises(SystemExit):
            watching.close()  # acted on once everything is closed
        self.assert_nothing_of_the_watchs(watching)

    def test_what_a_watch_that_ended_unclosed_left_is_cleared_and_another_watchs_is_not(self):
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        for pid in (ended.pid, os.getppid()):  # a watch that has ended, and one still running
            name = f"relay-watch-{pid}-0"
            tmux(self.cfg, "new-session", "-d", "-s", name, "-t", "=relay")
            tmux(self.cfg, "bind-key", "-T", name, "q", "detach-client")
        watching = watch.Watching(self.cfg, self.lives, start=0)
        self.addCleanup(watching.close)
        watching.open()
        sessions = set(tmux(self.cfg, "list-sessions", "-F", "#{session_name}").split())
        self.assertNotIn(f"relay-watch-{ended.pid}-0", sessions)
        self.assertEqual(tmux(self.cfg, "list-keys", "-T", f"relay-watch-{ended.pid}-0"), "")
        self.assertIn(f"relay-watch-{os.getppid()}-0", sessions)


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class LiveScreenTests(unittest.TestCase):
    """python3 -m Host watch itself, in a terminal of 200 by 50, on Relay Host's records (seed) and a tmux server of
    the test's own, with a stand-in for Relay Host's API."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        seed(self.cfg)
        relay = HostTmux(self.cfg)
        relay.ensure_server()
        relay.start("rc-relay-3f9a1b", [sys.executable, "-c", "import time; time.sleep(120)"], self.cfg.test_tmp)
        self.env = dict(os.environ, RELAY_HOST_ROOT=str(self.cfg.root), RELAY_HOST_SOCKET=self.cfg.socket,
                        RELAY_HOST_PORT=str(answering_host(self)), TERM="xterm-256color", LANG="en_US.UTF-8")

    def watch(self, **env) -> Terminal:
        return Terminal(self, [sys.executable, "-B", "-m", "Host", "watch"], rows=50, cols=200,
                        env=dict(self.env, **env), cwd=str(ROOT))

    def test_the_screen_shows_the_header_a_chat_and_the_keys_and_q_quits(self):
        screen = self.watch()
        shown = screen.until("Enter", " watch live · ", " quit")
        for part in ("Relay", "A move to Work is under way", "c.liu0309 active (week 7%)", "Claude Code 2.1.332",
                     "1 folder serving", "working", "Run ls with Bash, write ok", "in claude.ai", "Folders", "serving",
                     "Recent activity", "12:45", '"Old work" ended (other), so it rests as parked'):
            self.assertIn(part, shown)
        screen.type(b"q")
        self.assertEqual(screen.wait(), 0)

    def test_enter_on_a_chat_in_claude_ai_says_so_then_watches_its_server_and_q_comes_back(self):
        screen = self.watch()
        screen.until(" quit")
        screen.type(b"\r")
        screen.until("This chat runs inside the relay server; its full screen is in Claude's apps.")
        screen.until('Watching: relay server (for "Run ls with Bash, write ok")')
        sessions = tmux(self.cfg, "list-sessions", "-F", "#{session_name}").split()
        self.assertEqual(sorted(sessions), ["relay", f"relay-watch-{screen.pid}-0", f"relay-watch-{screen.pid}-1"])
        screen.read(0.3)
        mark = len(screen.read(0))
        screen.type(b"q")
        shown = screen.until(" quit", "Run ls with Bash, write ok", after=mark)  # the list again
        self.assertNotIn("tmux stopped showing it", shown[mark:])  # q is how it ends, with nothing to say
        host_fakes.wait_until(lambda: tmux(self.cfg, "list-sessions", "-F", "#{session_name}") == "relay",
                              message="the watch's sessions stayed")
        screen.type(b"q")
        self.assertEqual(screen.wait(), 0)

    def test_a_chats_subagents_and_shells_show_in_its_row(self):
        transcript = self.cfg.test_tmp / "chat.jsonl"
        host_fakes.run_in_background(transcript, "bdtaoz5og")
        for agent in ("a71a32e2b6", "a9c4e1f00d"):
            host_fakes.run_in_background(transcript, agent, agent=True)
        HostDB(self.cfg.db_path).upsert("sessions", {"id": FIRST, "transcript": str(transcript)})
        for env in ({}, {"LANG": "C", "LC_ALL": "C"}):  # the same words in a terminal that isn't UTF-8
            with self.subTest(**env):
                screen = self.watch(**env)
                screen.until("Run ls with Bash, write ok", "2 subagents, 1 shell working", " quit")
                screen.type(b"q")
                self.assertEqual(screen.wait(), 0)

    def test_a_terminal_that_isnt_utf8_gets_plain_characters(self):
        screen = self.watch(LANG="C", LC_ALL="C")  # Python 3.9 runs in UTF-8 mode here; curses doesn't
        shown = screen.until("Enter", " quit")
        for part in (" - Claude Code 2.1.332 - 1 folder serving", "* working", "^v", " choose - "):
            self.assertIn(part, shown)
        screen.type(b"q")
        self.assertEqual(screen.wait(), 0)

    def test_closing_the_terminal_while_watching_leaves_nothing_of_the_watchs(self):
        screen = self.watch()
        screen.until(" quit")
        screen.type(b"\r")
        screen.until('Watching: relay server (for "Run ls with Bash, write ok")')
        os.kill(screen.pid, signal.SIGHUP)  # as Terminal does to what runs in a window it closes
        self.assertIsNotNone(screen.wait())
        self.assertEqual(tmux(self.cfg, "list-sessions", "-F", "#{session_name}"), "relay")
        self.assertEqual(tmux(self.cfg, "list-clients"), "")


class CommandLineTests(unittest.TestCase):
    def test_watch_is_one_of_the_commands(self):
        out = io.StringIO()
        self.assertEqual(cli.main(["--help"], out=out), 0)
        self.assertIn("\n  watch ", out.getvalue())

    def test_watch_needs_a_terminal(self):
        cfg = host_fakes.make_host(self)
        out = io.StringIO()
        self.assertEqual(cli.main(["watch"], cfg=cfg, out=out, stdin=io.StringIO()), 2)
        self.assertEqual(out.getvalue(), "python3 -m Host watch draws a live screen, so it needs a terminal. Over SSH, "
                                         "give ssh -t.\n")
        self.assertFalse((cfg.logs / "host.log").exists())  # it writes nothing, its log line included


if __name__ == "__main__":
    unittest.main()
