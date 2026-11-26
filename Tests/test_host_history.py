import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, history, overlay  # noqa: E402
from Host.db import HostDB, session_object  # noqa: E402
from Host.imports import Importer  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.sessions import HELD, UNLISTED, Sessions  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.transfer import Transfer  # noqa: E402

FIXTURE = ROOT / "Tests" / "fixtures" / "transcript-2.1.330.jsonl"
SID = "66477517-8c6a-4417-a67f-14fc2b450f0c"  # a real 2.1.330 record: two turns appending to notes.txt
CWD = "/Users/charles/.relay-contracts/e2e/demo"
OTHER = "0b7a3c1e-2d4f-4a6b-8c9d-0e1f2a3b4c5d"


def user(text, **extra):
    return {"type": "user", "message": {"role": "user", "content": text}, "timestamp": "2026-11-25T16:00:00.000Z",
            "cwd": "/p", "isSidechain": False, **extra}


def assistant(*blocks, **extra):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)},
            "timestamp": "2026-11-25T16:00:01.000Z", "isSidechain": False, **extra}


def result(tool_id, text, error=False):
    return {"type": "user", "isSidechain": False, "timestamp": "2026-11-25T16:00:02.000Z",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": text,
                                                     "is_error": error}]}}


def kinds(events):
    return [(e["type"], e["data"].get("text") or e["data"].get("tool")) for e in events]


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / f"{SID}.jsonl"
        shutil.copy(FIXTURE, self.path)

    def write(self, *lines):
        path = self.tmp / f"{OTHER}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        return path

    def test_a_real_record_reads_as_the_events_a_live_session_gets(self):
        conversation = history.read(self.path)
        self.assertEqual((conversation.session, conversation.cwd, conversation.title),
                         (SID, CWD, "Notes.txt append second line"))
        events = conversation.events
        self.assertEqual([e["data"]["text"] for e in events if e["type"] == "message.user"],
                         ["Append a second line to notes.txt that says: there",
                          "Append a third line to notes.txt that says: again", "test"])
        replies = [e["data"]["text"] for e in events if e["type"] == "message.assistant"]
        self.assertEqual(len(replies), 3)
        self.assertTrue(replies[0].startswith("I added `there`"))
        self.assertTrue(replies[1].startswith("I added `again`"))
        self.assertTrue(replies[2].startswith("Hi, I'm here."))
        started = [e["data"] for e in events if e["type"] == "tool.started"]
        finished = [e["data"] for e in events if e["type"] == "tool.finished"]
        self.assertEqual(len(started), len(finished))
        self.assertEqual(started[0]["tool"], "Bash")
        self.assertTrue(started[0]["summary"].startswith("cat -A notes.txt"))
        failed = [f for f in finished if not f["ok"]]
        self.assertEqual(len(failed), 1)
        self.assertIn("illegal option", failed[0]["error"])
        self.assertEqual({f["toolUseId"] for f in finished}, {s["toolUseId"] for s in started})
        # Oldest first, numbered below every live event, each in its conversation, with its own time.
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(set(seqs)), len(seqs))
        self.assertTrue(all(seq < 0 for seq in seqs))
        self.assertTrue(all(e["session"] == SID and e["t"] > 1.7e9 for e in events))
        # A turn reads prompt, steps, then the reply.
        order = [e["type"] for e in events]
        self.assertEqual(order[0], "message.user")
        self.assertLess(order.index("tool.started"), order.index("message.assistant"))
        self.assertEqual(order[-1], "message.assistant")

    def test_only_what_you_typed_counts_as_a_prompt(self):
        pasted = '\n\n<pasted_content id="1">\nA long paste\n</pasted_content id="1">\n'
        path = self.write(user("<command-name>/clear</command-name>"), user("Caveat: local command output", isMeta=True),
                          user("[Request interrupted by user]"), user("Summary of earlier work", isCompactSummary=True),
                          user("A subagent's task", isSidechain=True), user(pasted), user("Fix the coupon bug"))
        conversation = history.read(path)
        self.assertEqual([e["data"]["text"] for e in conversation.events], ["A long paste", "Fix the coupon bug"])
        self.assertEqual(conversation.prompts, 2)

    def test_a_turn_ends_in_claudes_last_words(self):
        path = self.write(
            user("Fix the coupon bug"),
            assistant({"type": "thinking", "thinking": ""}, {"type": "text", "text": "Let me look."},
                      {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/p/src/cart.ts"}}),
            result("t1", "export function restoreCart() {}"),
            assistant({"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "bun test\nbun lint"}}),
            result("t2", "Exit code 1\n1 test failed", error=True),
            assistant({"type": "tool_use", "id": "t3", "name": "Task", "input": {"prompt": "x"}}, isSidechain=True),
            assistant({"type": "text", "text": "Fixed, but one test still fails."}),
            user("Thanks"))
        events = history.read(path).events
        self.assertEqual(kinds(events), [
            ("message.user", "Fix the coupon bug"),
            ("tool.started", "Read"), ("tool.finished", "Read"),
            ("tool.started", "Bash"), ("tool.finished", "Bash"),
            ("message.assistant", "Fixed, but one test still fails."),
            ("message.user", "Thanks")])
        self.assertEqual(events[1]["data"], {"toolUseId": "t1", "tool": "Read", "summary": "/p/src/cart.ts"})
        self.assertEqual(events[3]["data"]["summary"], "bun test")
        self.assertEqual(events[4]["data"], {"toolUseId": "t2", "tool": "Bash", "ok": False,
                                             "error": "Exit code 1\n1 test failed"})

    def test_wrapped_requests_read_as_what_was_asked(self):
        path = self.write(
            user('<current_message from="Charles">Draft the launch email</current_message>'),
            user('<thread_history>\nCharles: earlier</thread_history>\n<current_message from="Charles">Next step?'
                 '</current_message>'),
            user("<system-reminder>\nThe date is 2026-11-25.\n</system-reminder>\nFix the build"),
            user("<system-reminder>\nOnly context, nothing asked.\n</system-reminder>"),
            user('<scheduled-task name="nightly-reel-digest">\nSummarise yesterday\'s reels.\n</scheduled-task>'),
            user("<task-notification>\n<task-id>b1</task-id>\n<summary>Done</summary>\n</task-notification>"),
            user('Compare these:\n<pasted_content id="1">\nfirst\n</pasted_content id="1">\nand\n'
                 '<pasted_content id="2">\nsecond\n</pasted_content id="2">'),
            user('<cross-session-message from="local_99dd" name="Gleam service access check">\nThe travel bug is fixed.'
                 '\n</cross-session-message>'))
        conversation = history.read(path)
        self.assertEqual([e["data"]["text"] for e in conversation.events],
                         ["Draft the launch email", "Next step?", "Fix the build", "Summarise yesterday's reels.",
                          "Compare these:\nfirst\nand\nsecond", "The travel bug is fixed."])
        self.assertEqual(conversation.title, "Draft the launch email")

    def test_a_scheduled_task_is_titled_with_its_name(self):
        path = self.write(user('<scheduled-task name="nightly-reel-digest">\n<id>42</id>\n</scheduled-task>'))
        conversation = history.read(path)
        self.assertEqual(conversation.title, "Nightly reel digest")
        self.assertEqual(history.summary(path).title, "Nightly reel digest")

    def test_numbers_stay_put_as_the_record_grows(self):
        path = self.write(user("One"), assistant({"type": "text", "text": "First reply"}))
        before = [(e["seq"], e["type"]) for e in history.read(path).events]
        with path.open("a") as f:
            f.write(json.dumps(user("Two")) + "\n" + json.dumps(assistant({"type": "text", "text": "Second"})) + "\n")
        after = [(e["seq"], e["type"]) for e in history.read(path).events]
        self.assertEqual(after[:len(before)], before)
        self.assertEqual(len(after), 4)

    def test_untitled_conversations_take_their_first_prompt(self):
        long = "Rewrite the onboarding copy for the welcome screen so it sounds warmer and shorter"
        conversation = history.read(self.write(user(long)))
        self.assertEqual(conversation.title, long[:59].rstrip() + "…")
        self.assertIsNone(history.read(self.write(user("<command-name>/help</command-name>"))).title)

    def test_the_summary_reads_only_both_ends_of_a_long_record(self):
        lines = FIXTURE.read_text().splitlines()
        filler = json.dumps({"type": "api-request-blob", "blob": "x" * 4000})
        path = self.tmp / f"{SID}.jsonl"
        path.write_text("\n".join(lines[:12] + [filler] * 600 + lines[12:]) + "\n")
        summary = history.summary(path)
        self.assertEqual((summary.session, summary.cwd, summary.title), (SID, CWD, "Notes.txt append second line"))
        self.assertGreater(summary.prompts, 0)
        self.assertLess(summary.started, summary.updated)
        self.assertEqual(summary.updated, history.read(path).updated)

    def test_a_first_prompt_with_photos_is_found_however_long_its_line(self):
        # Photos travel inside the prompt's own line, so one line can run past the head the summary reads.
        photo = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 400_000}}
        asked = user([photo, photo, {"type": "text", "text": "Make these changes to the onboarding screen"}])
        filler = json.dumps({"type": "api-request-blob", "blob": "x" * 4000})
        path = self.tmp / f"{OTHER}.jsonl"
        path.write_text("\n".join([json.dumps(asked)] + [filler] * 300
                                  + [json.dumps(assistant({"type": "text", "text": "Done."}))]) + "\n")
        summary = history.summary(path)
        self.assertEqual((summary.prompts, summary.title), (1, "Make these changes to the onboarding screen"))

    def test_a_page_takes_the_newest_events_before_a_point(self):
        events = history.read(self.path).events
        page, more = history.page(events, None, 3)
        self.assertEqual((page, more), (events[-3:], True))
        page, more = history.page(events, events[2]["seq"], 10)
        self.assertEqual((page, more), (events[:2], False))


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class ImportTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        overlay.write_overlay(self.cfg)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan in ("a", "b"):
            self.plans.add(plan, f"Plan {plan.upper()}")
            host_fakes.sign_in(self.cfg, plan, email=f"{plan}{plan}@example.com")
        self.plans.refresh()
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans)
        self.sessions.settle = 0.2
        self.ingest = Ingest(self.db, self.cfg)
        self.importer = Importer(self.db, self.cfg, self.plans)
        # The record's own folder, so a resumed conversation has somewhere to run.
        self.cwd = self.cfg.test_tmp / "projects" / "demo"
        self.cwd.mkdir(parents=True)
        self.record = self.add_record(SID)

    def add_record(self, sid, text=None, age=600.0):
        folder = self.cfg.shared_home / "projects" / "-tmp-demo"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{sid}.jsonl"
        if text is None:
            text = FIXTURE.read_text().replace(CWD, str(self.cwd))
        path.write_text(text)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def created(self):
        return [e["data"]["session"]["id"] for e in self.db.events_after(0, 10000) if e["type"] == "session.created"]

    def app_record(self, sid, age=600.0, **fields):
        """The Claude app's own record of a conversation, as it keeps one for each it runs."""
        folder = self.cfg.claude_app / "claude-code-sessions" / "0f1e2d3c" / "4b5a6978"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"local_{sid[::-1]}.json"
        path.write_text(json.dumps({"sessionId": f"local_{sid[::-1]}", "cliSessionId": sid, "cwd": str(self.cwd),
                                    **fields}))
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def updates(self, sid):
        return [e["data"]["session"] for e in self.db.events_after(0, 10000)
                if e["type"] == "session.updated" and e["session"] == sid]

    def test_conversations_relay_didnt_start_become_parked_sessions(self):
        self.assertEqual(self.importer.scan(), [SID])
        row = self.db.get("sessions", SID)
        self.assertEqual((row["state"], row["plan"], row["cwd"], row["title"], row["transcript"]),
                         ("parked", "a", str(self.cwd), "Notes.txt append second line", str(self.record)))
        self.assertIsNotNone(row["imported"])
        self.assertIsNone(row["history_until"])
        self.assertLess(row["created"], row["updated"])
        self.assertEqual(self.created(), [SID])
        # Once is enough.
        self.assertEqual(self.importer.scan(), [])
        self.assertEqual(self.created(), [SID])
        # Parked with no program: the reaper leaves it be.
        self.sessions.reap()
        self.assertEqual(self.db.get("sessions", SID)["state"], "parked")

    def test_the_release_checks_chats_are_never_listed(self):
        # A chat of the release check's in its folder, which a restart cut short before the check deleted it.
        self.add_record(OTHER, text=FIXTURE.read_text().replace(CWD, str(self.cfg.check_root)))
        self.assertEqual(self.importer.scan(), [SID])
        self.assertIsNone(self.db.get("sessions", OTHER))
        self.assertEqual(self.importer.scan(), [])

    def test_a_listed_conversation_keeps_up_with_its_record(self):
        self.importer.scan()
        # It goes on in another Claude on the mini: a new title, a later turn.
        later = json.dumps({"type": "ai-title", "aiTitle": "Notes, three lines"}) + "\n" + json.dumps(
            {**user("And a fourth"), "cwd": str(self.cwd), "timestamp": "2026-11-26T09:00:00.000Z"}) + "\n"
        with self.record.open("a") as f:
            f.write(later)
        stamp = time.time() - 600
        os.utime(self.record, (stamp, stamp))
        self.assertEqual(self.importer.scan(), [])
        row = self.db.get("sessions", SID)
        self.assertEqual(row["title"], "Notes, three lines")
        self.assertEqual(row["updated"], history.read(self.record).updated)
        updates = [e["data"] for e in self.db.events_after(0, 10000) if e["type"] == "session.updated"]
        self.assertEqual(updates[-1]["session"]["title"], "Notes, three lines")
        # Unchanged since: nothing more to say.
        self.importer.scan()
        self.assertEqual(len([e for e in self.db.events_after(0, 10000) if e["type"] == "session.updated"]),
                         len(updates))

    def test_the_claude_apps_own_name_task_and_folder_win(self):
        gleam = self.cfg.test_tmp / "projects" / "gleam"
        self.app_record(SID, title="Notes, as the app names it", scheduledTaskId="nightly-notes", originCwd=str(gleam))
        self.assertEqual(self.importer.scan(), [SID])
        found = session_object(self.db.get("sessions", SID))
        self.assertEqual((found["title"], found["scheduledTask"], found["project"], found["archived"]),
                         ("Notes, as the app names it", "nightly-notes", "gleam", False))
        self.assertEqual(self.created(), [SID])

    def test_a_rename_or_archive_in_the_claude_app_follows_into_relay(self):
        self.app_record(SID, title="First name")
        self.importer.scan()
        self.assertEqual(self.db.get("sessions", SID)["title"], "First name")
        self.app_record(SID, age=500, title="Second name")
        self.importer.scan()
        self.assertEqual(self.db.get("sessions", SID)["title"], "Second name")
        self.assertEqual(self.updates(SID)[-1]["title"], "Second name")
        # Archived in the app: it leaves Relay's list, and says so to anyone showing it.
        self.app_record(SID, age=400, title="Second name", isArchived=True)
        self.importer.scan()
        self.assertTrue(self.updates(SID)[-1]["archived"])
        self.assertNotIn(SID, [s["id"] for s in self.sessions.objects()])
        self.app_record(SID, age=300, title="Second name", isArchived=False)
        self.importer.scan()
        self.assertFalse(self.updates(SID)[-1]["archived"])
        self.assertIn(SID, [s["id"] for s in self.sessions.objects()])
        # Nothing new in the app: nothing more to say.
        count = len(self.updates(SID))
        self.importer.scan()
        self.assertEqual(len(self.updates(SID)), count)

    def test_a_scheduled_run_is_marked_from_its_record_alone(self):
        self.add_record(OTHER, text=json.dumps({**user('<scheduled-task name="nightly-reposts">\nRepost the best reel.\n'
                                                       '</scheduled-task>'), "cwd": str(self.cwd)}) + "\n")
        self.importer.scan()
        found = session_object(self.db.get("sessions", OTHER))
        self.assertEqual((found["title"], found["scheduledTask"]), ("Nightly reposts", "nightly-reposts"))

    def test_relays_own_empty_and_still_changing_records_stay_out(self):
        own = self.sessions.create(self.cwd)
        self.add_record(own)
        self.add_record(OTHER, text=json.dumps(user("<command-name>/help</command-name>")) + "\n")
        fresh = "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b"
        self.add_record(fresh, age=5)
        self.add_record("not-a-conversation")
        self.assertEqual(self.importer.scan(), [SID])
        self.assertIsNone(self.db.get("sessions", OTHER))
        self.assertIsNone(self.db.get("sessions", fresh))

    def test_an_imported_conversation_shows_its_record_then_what_relay_saw(self):
        self.importer.scan()
        record = history.read(self.record).events
        created = [e for e in self.db.events_after(0, 10000) if e["session"] == SID]
        self.assertEqual([e["type"] for e in created], ["session.created"])
        events, more = self.sessions.timeline(SID)
        self.assertEqual((events, more), (record + created, False))
        # Relay runs it from here on: the record's later turns come from the hooks instead.
        cut = record[3]["t"] + 0.0001
        self.db.upsert("sessions", {"id": SID, "history_until": cut})
        live = self.db.add_event(SID, "message.user", {"text": "Now a fourth line", "promptId": None})
        events, more = self.sessions.timeline(SID)
        self.assertEqual([e["seq"] for e in events],
                         [e["seq"] for e in record if e["t"] < cut] + [created[0]["seq"], live])
        # Paging walks back from the live events into the record.
        events, more = self.sessions.timeline(SID, limit=2)
        self.assertTrue(more)
        self.assertEqual(events[-1]["seq"], live)
        older, more = self.sessions.timeline(SID, before=events[0]["seq"], limit=50)
        self.assertFalse(more)
        self.assertEqual([e["seq"] for e in older + events],
                         [e["seq"] for e in record if e["t"] < cut] + [created[0]["seq"], live])

    def test_your_first_message_resumes_it_and_live_events_take_over(self):
        self.importer.scan()
        self.sessions.queue_prompt(SID, "p1", "Add a fourth line")
        host_fakes.wait_until(lambda: (self.ingest.poll(), self.sessions.deliver(),
                                       self.db.get("prompts", "p1")["status"])[2] == "delivered",
                              timeout=15, message="the prompt never reached the resumed conversation")
        launches = [c["argv"][:2] for c in host_fakes.calls(self.cfg, "session")]
        self.assertEqual(launches, [["--resume", SID]])
        row = self.db.get("sessions", SID)
        self.assertIsNotNone(row["history_until"])
        self.assertLessEqual(row["history_until"], time.time())

    def test_a_conversation_open_elsewhere_waits_until_its_closed(self):
        self.importer.scan()
        holder = {"pid": 4242}
        self.sessions.holder = lambda claude_id: holder["pid"] if claude_id == SID else None
        with self.assertRaises(HostError) as caught:
            self.sessions.resume(SID)
        self.assertEqual((str(caught.exception), caught.exception.status), (HELD, 409))
        self.sessions.queue_prompt(SID, "p1", "Add a fourth line")
        self.sessions.deliver()
        self.sessions.deliver()
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])
        notices = [e["data"] for e in self.db.events_after(0, 10000) if e["type"] == "notice" and e["session"] == SID]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["level"], "warn")
        self.assertIn("open in another program on the mini", notices[0]["text"])
        # Closed there: the next try after the wait starts it.
        holder["pid"] = None
        self.sessions._held_elsewhere[SID] = 0.0
        host_fakes.wait_until(lambda: (self.ingest.poll(), self.sessions.deliver(),
                                       self.db.get("prompts", "p1")["status"])[2] == "delivered",
                              timeout=15, message="the prompt never went out once the other Claude closed it")

    def test_a_conversation_relay_cant_check_isnt_said_to_be_open_elsewhere(self):
        self.importer.scan()
        self.sessions.holder = lambda claude_id: UNLISTED  # the mini's programs couldn't be listed
        with self.assertRaises(HostError) as caught:
            self.sessions.resume(SID)
        self.assertEqual((str(caught.exception), caught.exception.status),
                         ("Relay couldn't check whether another program on the mini has this conversation open. Try "
                          "again in a moment.", 503))
        self.assertEqual([e for e in self.db.events_after(0, 10000) if e["type"] == "notice"], [])
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])

    def test_a_transfer_leaves_conversations_relay_never_ran(self):
        self.importer.scan()
        transfer = Transfer(self.db, self.cfg, self.sessions, self.plans, sync=self.ingest.poll)
        result = transfer.run("b")
        self.assertEqual(result["phase"], "done")
        moved = [e for e in self.db.events_after(0, 10000) if e["type"] == "session.moved" and e["session"] == SID]
        self.assertEqual(moved, [])
        journal = self.db.get("transfers", result["id"])
        self.assertNotIn(SID, [entry["id"] for entry in journal["data"]["sessions"]])


class MigrationTests(unittest.TestCase):
    def test_an_older_database_gains_the_import_columns(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = tmp / "host.db"
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, plan TEXT, cwd TEXT, title TEXT, state TEXT, "
                     "created REAL, updated REAL, transcript TEXT, model TEXT, permission_mode TEXT, pid INTEGER, "
                     "pid_start TEXT, archived INTEGER NOT NULL DEFAULT 0)")
        conn.execute("INSERT INTO sessions(id, state) VALUES ('s1', 'idle')")
        conn.commit()
        conn.close()
        db = HostDB(path)
        columns = {row[1] for row in db.conn().execute("PRAGMA table_info(sessions)")}
        self.assertLessEqual({"imported", "history_until", "task", "origin"}, columns)
        self.assertEqual(db.get("sessions", "s1")["state"], "idle")


if __name__ == "__main__":
    unittest.main()
