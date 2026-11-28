import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Contracts.c1_prompt_delivery import PROMPTS  # noqa: E402
from Host import config, db as hostdb, ingest  # noqa: E402

FIXTURE = ROOT / "Tests" / "fixtures" / "host-hooks-2.1.330.jsonl"
C2 = "2cd7da72-3857-44a0-8900-6826c9ce6178"  # a whole recorded session: two turns, a permission, a question
C1 = "a3e66106-43fb-427c-879b-2d8bf494f08b"  # C1's long paste
LONG_PROMPT = PROMPTS[3]
CONTENT = ("message.user", "message.assistant")


def fixture(session=None):
    records = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    return [r for r in records if session is None or r["data"].get("session_id") == session]


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = config.HostConfig(self.tmp).ensure()
        self.db = hostdb.HostDB(self.cfg.db_path)
        self.plan_a, self.plan_b = str(self.cfg.plan_dir("a")), str(self.cfg.plan_dir("b"))
        self.db.upsert("plans", {"id": "a", "label": "Plan A", "priority": 0, "config": self.plan_a})
        self.db.upsert("plans", {"id": "b", "label": "Plan B", "priority": 1, "config": self.plan_b})
        self.db.set_setting("current_plan", "a")
        for sid in (C2, C1):
            self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": "/Users/charles/.relay-contracts/project",
                                        "state": "starting", "created": 1.0, "updated": 1.0})
        self.ingest = ingest.Ingest(self.db, self.cfg)

    def spool(self, records, config=None, relay=None):
        for r in records:
            session = relay or r["data"].get("session_id")
            line = {"t": r["t"], "event": r["event"], "data": r["data"], "config": config or self.plan_a,
                    "relay": relay}
            with open(self.cfg.spool / f"{session}.jsonl", "a") as f:
                f.write(json.dumps(line) + "\n")

    def spool_raw(self, name, records):
        with open(self.cfg.spool / f"{name}.jsonl", "a") as f:
            for record in records:
                f.write(json.dumps(record) + "\n")

    def events(self, session=None, types=None):
        return [e for e in self.db.events_after(0, 10000)
                if (session is None or e["session"] == session) and (types is None or e["type"] in types)]

    def states(self, session):
        return [e["data"]["state"] for e in self.events(session, ("session.state",))]

    def state_of(self, session):
        return self.db.get("sessions", session)["state"]

    def record(self, event, t, session=C2, **data):
        return {"t": t, "event": event, "data": dict(session_id=session, hook_event_name=event, **data)}

    def test_an_iso_time_reads_as_unix_seconds_and_anything_else_as_none(self):
        self.assertEqual(ingest.parse_iso("2026-12-18T19:35:26.664Z"), 1797622526.664)
        self.assertEqual(ingest.parse_iso("2026-12-18T19:35:26+00:00"), 1797622526.0)
        for value in (None, "", "tomorrow", 1797550526, True):
            with self.subTest(value=value):
                self.assertIsNone(ingest.parse_iso(value))

    def test_a_real_turn_keeps_neither_its_prompt_nor_its_reply(self):   # final review, Minor 1
        # No screen reads what a chat said, which Claude's apps show, and every stream carries each event: a prompt
        # keeps only what tells Relay's own turns from Charles's (_relays_turn), and a reply keeps nothing.
        records = fixture(C2)
        first_stop = next(i for i, r in enumerate(records) if r["event"] == "Stop")
        self.spool(records[:first_stop + 1])
        self.ingest.poll()
        self.assertEqual([(e["type"], e["data"]) for e in self.events(C2, CONTENT)],
                         [("message.user", {"promptId": None})])
        # A tool step, a permission or a question, from a program an earlier Relay started with hooks for them, is
        # Claude's apps' to show: it makes no event, and no request waits on a screen.
        self.assertEqual(self.events(C2, ("notice", "tool.started", "tool.finished", "request.opened")), [])
        self.spool(records[first_stop + 1:])
        self.ingest.poll()
        self.assertEqual([e["data"] for e in self.events(C2, CONTENT)], [{"promptId": None}] * 3)
        self.assertNotIn("needs_you", self.states(C2))

    def test_states_follow_the_hooks(self):
        self.spool(fixture(C2))
        self.ingest.poll()
        # Three turns, then the program ended while idle: parked, so the next prompt starts it again.
        self.assertEqual(self.states(C2), ["idle", "running", "idle", "running", "idle", "running", "idle", "parked"])
        session = self.db.get("sessions", C2)
        self.assertEqual(session["model"], "claude-haiku-5-5")
        self.assertEqual(session["effort"], "medium")  # Stop and the status line report {"level": "medium"}
        self.assertTrue(session["transcript"].endswith(C2 + ".jsonl"))
        self.assertEqual(session["title"], "Relay-c2-allow.txt touch")  # Claude Code's own name for it
        self.assertEqual(session["permission_mode"], "default")
        # A program that ends mid-turn is stopped, and nothing is resent on its own.
        t = 1795269000.0
        self.spool([self.record("UserPromptSubmit", t, prompt="go on"), self.record("SessionEnd", t + 1,
                                                                                    reason="other")])
        self.ingest.poll()
        self.assertEqual(self.states(C2)[-2:], ["running", "stopped"])
        # A failed turn is an error with StopFailure's type. 2.1.330 never recorded one, so this is built
        # from the documented fields.
        self.spool([self.record("SessionStart", t + 2, source="resume", model="claude-haiku-5-5"),
                    self.record("UserPromptSubmit", t + 3, prompt="again"),
                    self.record("StopFailure", t + 4, error="server_error")])
        self.ingest.poll()
        self.assertEqual(self.events(C2, ("session.state",))[-1]["data"], {"state": "error", "error": "server_error"})
        # Auto-compaction can start a session again mid-turn: it's still running, so no prompt is pasted into it.
        self.spool([self.record("UserPromptSubmit", t + 4.5, prompt="a long job"),
                    self.record("PreCompact", t + 4.6, trigger="auto"),
                    self.record("SessionStart", t + 4.7, source="compact", model="claude-haiku-5-5")])
        self.ingest.poll()
        self.assertEqual(self.state_of(C2), "running")

    def test_a_long_paste_matches_its_prompt(self):
        self.db.upsert("prompts", {"id": "p-long", "session": C1, "text": LONG_PROMPT, "status": "sent",
                                   "created": 1.0, "sent": 2.0})
        self.spool(fixture(C1))
        self.ingest.poll()
        self.assertEqual(self.db.get("prompts", "p-long")["status"], "delivered")
        self.assertEqual([e["data"] for e in self.events(C1, ("prompt.status",))],
                         [{"id": "p-long", "status": "delivered"}])
        (user,) = self.events(C1, ("message.user",))
        self.assertEqual(user["data"], {"promptId": "p-long"})  # matched, the wrapper gone
        # Titled with the start of what was asked, cut off where it shows it was cut.
        title = self.db.get("sessions", C1)["title"]
        self.assertEqual((len(title), title[-1]), (60, "…"))
        self.assertTrue(LONG_PROMPT.startswith(title[:-1]))
        self.assertEqual(self.events(C1, ("session.updated",))[-1]["data"]["session"]["title"], title)
        # A prompt typed in the terminal matches nothing and leaves a sent prompt alone.
        self.db.upsert("prompts", {"id": "p-other", "session": C1, "text": "Something else", "status": "sent",
                                   "created": 3.0, "sent": 4.0})
        self.spool([self.record("UserPromptSubmit", 1795571100.0, session=C1, prompt="typed by hand")])
        self.ingest.poll()
        self.assertEqual(self.events(C1, ("message.user",))[-1]["data"], {"promptId": None})
        self.assertEqual(self.db.get("prompts", "p-other")["status"], "sent")

    def test_statusline_updates_the_plans_usage(self):
        lines = [r for r in fixture(C2) if r["event"] == "statusline"]
        self.spool(lines)
        self.ingest.poll()
        last = lines[-1]
        expected = {"fiveHour": None, "sevenDay": {"usedPercentage": 0.0, "resetsAt": 1795773600.0},
                    "observedAt": last["t"]}
        self.assertEqual(self.db.get("plans", "a")["usage"], expected)
        # The same reading again and again is one event, not one per status line.
        (usage,) = self.events(None, ("plan.usage",))
        self.assertEqual(usage["data"], {"plan": "a", "usage": dict(expected, observedAt=lines[1]["t"])})
        # A status line counts for the plan whose folder ran it, even if the session has moved since.
        self.db.upsert("sessions", {"id": C2, "plan": "b"})
        moved = dict(last, t=last["t"] + 5, data=dict(last["data"], rate_limits={
            "five_hour": {"used_percentage": 40, "resets_at": 1795280000},
            "seven_day": {"used_percentage": 5, "resets_at": 1795773600}}))
        self.spool([moved])
        self.ingest.poll()
        self.assertEqual(self.db.get("plans", "a")["usage"]["fiveHour"], {"usedPercentage": 40.0,
                                                                         "resetsAt": 1795280000.0})
        self.assertIsNone(self.db.get("plans", "b")["usage"])

    def test_a_rate_limit_failure_marks_its_plan_limited(self):
        t = 1795269000.0
        self.spool([self.record("SessionStart", t, source="startup", model="m"),
                    self.record("UserPromptSubmit", t + 1, prompt="work"),
                    self.record("StopFailure", t + 2, error="rate_limit")])
        self.ingest.poll()
        self.assertEqual(self.events(C2, ("session.state",))[-1]["data"], {"state": "error", "error": "rate_limit"})
        self.assertGreater(self.db.get("plans", "a")["usage"]["limitedUntil"], t)

    def test_the_effort_a_turn_ran_at_is_kept(self):
        # A Remote Control chat may run no status line, and its Stop says the effort as well.
        t = 1795269000.0
        self.spool([self.record("SessionStart", t, source="startup", model="claude-opus-5-5"),
                    self.record("UserPromptSubmit", t + 1, prompt="work"),
                    self.record("Stop", t + 2, effort={"level": "xhigh"}, last_assistant_message="Done")])
        self.ingest.poll()
        self.assertEqual(self.db.get("sessions", C2)["effort"], "xhigh")
        self.spool([self.record("Stop", t + 3, effort={"level": "extreme"})])  # not a level --effort takes
        self.ingest.poll()
        self.assertEqual(self.db.get("sessions", C2)["effort"], "xhigh")

    def test_claude_codes_notifications_are_not_notices(self):
        # Claude Code tells its terminal it needs permission, is waiting or needs attention. Only Relay's own sessions
        # report them, and only the chat window showed one: the panel's notices are what Charles acts on.
        self.spool([self.record("Notification", 10.0, message="Claude needs your permission",
                                notification_type="permission_prompt"),
                    self.record("Notification", 11.0, message="Claude is waiting for your input",
                                notification_type="idle_prompt"),
                    self.record("Notification", 12.0, message="Claude Code needs your attention",
                                notification_type="something_new")])
        self.ingest.poll()
        self.assertEqual(self.events(C2, ("notice",)), [])

    def test_poll_never_reads_a_line_twice(self):
        records = fixture(C2)
        self.spool(records[:6])
        self.ingest.poll()
        first = len(self.events())
        self.ingest.poll()
        self.assertEqual(len(self.events()), first)
        # A line the hook is still writing waits until it's whole.
        line = json.dumps({"t": records[6]["t"], "event": records[6]["event"], "data": records[6]["data"],
                           "config": self.plan_a, "relay": None})
        path = self.cfg.spool / f"{C2}.jsonl"
        with open(path, "a") as f:
            f.write(line[:40])
        self.ingest.poll()
        self.assertEqual(len(self.events()), first)
        with open(path, "a") as f:
            f.write(line[40:] + "\n")
        self.spool(records[7:])
        # A new Ingest, as after a daemon restart, starts where the last one stopped.
        ingest.Ingest(self.db, self.cfg).poll()
        self.ingest.poll()
        once = self.events()
        self.assertEqual(len([e for e in once if e["type"] == "message.user"]), 3)
        self.assertEqual(len([e for e in once if e["type"] == "session.state"]), len(self.states(C2)))

    def test_a_poll_with_nothing_new_writes_nothing(self):   # /simplify D3: the daemon polls four times a second
        records = fixture(C2)
        self.spool(records[:6])  # its first turn, under way
        self.ingest.poll()
        seen = len(self.events())
        with mock.patch.object(self.db, "transaction", wraps=self.db.transaction) as transaction:
            self.assertEqual(self.ingest.poll(), 0)
            transaction.assert_not_called()
            self.spool(records[6:10])  # on to the turn's Stop
            self.assertEqual(self.ingest.poll(), 4)
            self.assertTrue(transaction.called)
        self.assertEqual(self.state_of(C2), "idle")
        self.assertGreater(len(self.events()), seen)

    def test_a_spool_file_is_emptied_once_read_and_its_chat_at_rest(self):   # final review, Minor 1
        # The spool would hold every hook's payload, every prompt and reply among them, for ever.
        path = self.cfg.spool / f"{C2}.jsonl"
        self.spool(fixture(C2))  # three turns, then its program ended: at rest
        self.ingest.poll()
        self.assertGreater(path.stat().st_size, 0)  # read, and what it led to stored, before any of it goes
        self.ingest.poll()
        self.assertEqual((path.stat().st_size, self.db.setting("spool:" + path.name)), (0, 0))
        seen = len(self.events())
        # What comes after is read once, from the start of the emptied file.
        self.spool([self.record("SessionStart", 1795269000.0, source="resume", model="claude-haiku-5-5")])
        self.ingest.poll()
        self.ingest.poll()
        self.assertEqual((self.state_of(C2), len(self.events()) - seen), ("idle", 1))
        self.assertGreater(path.stat().st_size, 0)  # its chat runs: nothing goes
        # A file of a chat Relay doesn't know is emptied too, once read.
        stray = self.cfg.spool / "unknown.jsonl"
        self.spool_raw("unknown", [{"t": 1.0, "event": "statusline", "relay": None, "config": None, "data": {}}])
        self.ingest.poll()
        self.ingest.poll()
        self.assertEqual(stray.stat().st_size, 0)

    def test_a_spool_file_isnt_emptied_while_a_hook_writes_to_it(self):   # final review, Minor 1
        # Each hook writes its line whole under a lock on the file (Host/hook.py): one on its way holds the file.
        path = self.cfg.spool / f"{C2}.jsonl"
        self.spool(fixture(C2))
        self.ingest.poll()
        writing = os.open(str(path), os.O_WRONLY | os.O_APPEND)
        try:
            fcntl.flock(writing, fcntl.LOCK_EX)
            self.ingest.poll()
            self.assertGreater(path.stat().st_size, 0)
            os.write(writing, (json.dumps({"t": 1795269000.0, "event": "SessionStart", "relay": None,
                                           "config": self.plan_a, "data": {"session_id": C2, "source": "resume",
                                                                           "hook_event_name": "SessionStart"}})
                               + "\n").encode())
        finally:
            os.close(writing)  # the lock goes with it
        self.ingest.poll()
        self.assertEqual(self.state_of(C2), "idle")  # the line written under the lock was read, not lost
        # One Relay can't write to is left as it is, and every poll still reads what comes.
        self.assertTrue(hostdb.set_state(self.db, C2, "parked"))  # at rest again
        os.chmod(path, 0o400)
        try:
            self.ingest.poll()
            self.assertGreater(path.stat().st_size, 0)
        finally:
            os.chmod(path, 0o600)


    def test_a_chat_a_server_started_is_adopted(self):
        t = 1795269000.0
        self.spool_raw("chat-1", [{"t": t, "event": "SessionStart", "relay": None, "config": self.plan_a,
                                   "data": {"session_id": "chat-1", "cwd": "/Users/charles/Developer/relay",
                                            "transcript_path": "/x/chat-1.jsonl", "source": "startup"}}])
        self.ingest.poll()
        row = self.db.get("sessions", "chat-1")
        self.assertEqual((row["plan"], row["remote"], row["state"], row["cwd"], row["transcript"]),
                         ("a", "server", "idle", "/Users/charles/Developer/relay", "/x/chat-1.jsonl"))
        self.assertEqual(len(self.events("chat-1", ("session.created",))), 1)
        self.spool_raw("chat-1", [{"t": t + 1, "event": "UserPromptSubmit", "relay": None, "config": self.plan_a,
                                   "data": {"session_id": "chat-1", "prompt": "hi"}}])
        self.ingest.poll()
        self.assertEqual(self.db.get("sessions", "chat-1")["state"], "running")

    def test_a_chats_clocks_count_from_what_was_done_in_claudes_apps(self):
        # Bringing a chat back and closing its window count from its last prompt or reply in Claude's apps, never
        # from what Relay did: Relay's own prompt, and the reply to it, leave the clock alone.
        t = 1795269000.0

        def hook(event, at, **data):
            return {"t": at, "event": event, "relay": None, "config": self.plan_a,
                    "data": dict(session_id="chat-1", hook_event_name=event, **data)}
        self.spool_raw("chat-1", [hook("SessionStart", t, cwd="/x", transcript_path="/x/chat-1.jsonl",
                                       source="startup")])
        self.ingest.poll()
        row = self.db.get("sessions", "chat-1")
        self.assertEqual((row["last_activity"], row["last_start"]), (t, t))  # it began in Claude's app
        self.spool_raw("chat-1", [hook("UserPromptSubmit", t + 10, prompt="Fix the lesson list"),
                                  hook("Stop", t + 20, last_assistant_message="Done")])
        self.ingest.poll()
        self.assertEqual(self.db.get("sessions", "chat-1")["last_activity"], t + 20)
        self.db.upsert("prompts", {"id": "p-relay", "session": "chat-1", "text": "Carry on", "status": "sent",
                                   "created": t + 30, "sent": t + 30, "delivered": None})
        self.spool_raw("chat-1", [hook("SessionStart", t + 29, source="resume"),
                                  hook("UserPromptSubmit", t + 31, prompt="Carry on"),
                                  hook("Stop", t + 40, last_assistant_message="Carried on")])
        self.ingest.poll()
        row = self.db.get("sessions", "chat-1")
        self.assertEqual((row["last_activity"], row["last_start"]), (t + 20, t + 29))
        self.assertEqual(self.db.get("prompts", "p-relay")["status"], "delivered")

    def test_only_a_session_start_from_a_known_plan_adopts_a_chat(self):
        t = 1795269000.0
        data = {"session_id": "chat-2", "cwd": "/x", "transcript_path": "/x/chat-2.jsonl", "source": "startup"}
        self.spool_raw("chat-2", [
            {"t": t, "event": "UserPromptSubmit", "relay": None, "config": self.plan_a,
             "data": {"session_id": "chat-2", "prompt": "hi"}},
            {"t": t, "event": "SessionStart", "relay": None, "config": str(self.tmp / "other"), "data": data},
            {"t": t, "event": "SessionStart", "relay": None, "config": None, "data": data}])
        self.ingest.poll()
        self.assertIsNone(self.db.get("sessions", "chat-2"))

if __name__ == "__main__":
    unittest.main()
