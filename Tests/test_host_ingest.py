import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Contracts.c1_prompt_delivery import PROMPTS  # noqa: E402
from Host import HostError, config, db as hostdb, ingest, notices, sessions, titles, transcripts, usage_probe  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.transfer import Transfer, clock  # noqa: E402

FIXTURE = ROOT / "Tests" / "fixtures" / "host-hooks-2.1.330.jsonl"
C2 = "2cd7da72-3857-44a0-8900-6826c9ce6178"  # a whole recorded session: two turns, a permission, a question
C1 = "a3e66106-43fb-427c-879b-2d8bf494f08b"  # C1's long paste
LONG_PROMPT = PROMPTS[3]
CONTENT = ("message.user", "message.assistant")
SIGNED_IN = {"loggedIn": True, "authMethod": "claude.ai"}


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

    def status_line(self, t, config=None, session=C2, **windows):
        """A chat's status line at t, under plan a unless `config` names another plan's folder, reporting each window
        given, five_hour or seven_day, as (used_percentage, resets_at)."""
        limits = {name: {"used_percentage": used, "resets_at": resets} for name, (used, resets) in windows.items()}
        self.spool_raw(session, [{"t": t, "event": "statusline", "relay": None, "config": config or self.plan_a,
                                  "data": {"session_id": session, "rate_limits": limits}}])
        self.ingest.poll()

    def screen(self, plan_id, t, five_hour=None, seven_day=None, **models):
        """The plan's /usage screen read at t, stored as the usage probe stores a reading: each window it showed as
        (used percentage, reset time), and each model's own week by its name (Fable=(51, week))."""
        def window(shown):
            return None if shown is None else {"usedPercentage": float(shown[0]), "resetsAt": shown[1]}
        reading = {"fiveHour": window(five_hour), "sevenDay": window(seven_day),
                   "models": {name: window(shown) for name, shown in models.items()}, "observedAt": t}
        usage_probe.UsageProbe(self.db, self.cfg, None, None)._store(plan_id, reading, t)

    def signed_in_plans(self):
        """Plans a and b signed in, so their status says only what their usage does."""
        for plan_id in ("a", "b"):
            self.db.upsert("plans", {"id": plan_id, "auth": SIGNED_IN})
        return Plans(self.db, self.cfg)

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

    def test_a_status_line_alone_never_makes_a_plan_full(self):   # Ruling 38
        # The old app's record of one account: its status line read the week at 100% four minutes after the /usage
        # screen read it at 62%, and the account wasn't full.
        plans, now = self.signed_in_plans(), time.time()
        week = now + 3 * 86400
        self.screen("a", now - 240, seven_day=(62, week))
        self.status_line(now, seven_day=(100, week))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual(usage["sevenDay"], {"usedPercentage": 100.0, "resetsAt": week})  # what the panel shows
        self.assertEqual(usage["screen"], {"fiveHour": None, "sevenDay": {"usedPercentage": 62.0, "resetsAt": week},
                                           "observedAt": now - 240})
        self.assertFalse(ingest.is_limited(usage, now))
        row = plans.require("a")
        self.assertEqual((plans.status(row, now), plans.no_room(row, now)), ("ok", None))
        Transfer(self.db, self.cfg, None, plans)._require_room("a")  # a move to it goes ahead

    def test_a_status_line_keeps_each_models_week_the_screen_read(self):
        # A status line reports the session and the week for all models alone. Each model's own week is the /usage
        # screen's to say, and its last reading stands until the next.
        now = time.time()
        week = now + 3 * 86400
        self.screen("a", now - 240, seven_day=(86, week), Fable=(51, week))
        fable = {"Fable": {"usedPercentage": 51.0, "resetsAt": week}}
        self.assertEqual(self.db.get("plans", "a")["usage"]["models"], fable)
        seen = len(self.events(None, ("plan.usage",)))
        self.status_line(now, seven_day=(87, week))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["sevenDay"]["usedPercentage"], usage["models"]), (87.0, fable))
        self.assertEqual(self.events(None, ("plan.usage",))[-1]["data"]["usage"]["models"], fable)
        # The same status line again changes nothing, and says nothing.
        self.status_line(now + 1, seven_day=(87, week))
        self.assertEqual(len(self.events(None, ("plan.usage",))), seen + 1)
        # The screen's next reading says what each model's week is now: one it no longer shows is gone.
        self.screen("a", now + 60, seven_day=(88, week))
        self.assertEqual(self.db.get("plans", "a")["usage"]["models"], {})
        self.status_line(now + 120, seven_day=(88, week))
        self.assertEqual(self.db.get("plans", "a")["usage"]["models"], {})
        # A plan whose usage has no screen reading yet gets no model weeks from a status line.
        self.status_line(now, config=self.plan_b, session=C1, seven_day=(5, week))
        self.assertNotIn("models", self.db.get("plans", "b")["usage"])

    def test_a_screen_that_shows_no_week_keeps_the_weeks_it_knew_until_they_reset(self):
        # On 2026-12-05 one /usage reading of a plan out of its week drew the session alone, of the 5,390 the mini read
        # that week. The panel lost the week that held the plan full, and each model's, until the next reading.
        plans, now = self.signed_in_plans(), time.time()
        week = now + 2000
        self.screen("a", now - 900, five_hour=(0, None), seven_day=(100, week), Fable=(9, week - 60))
        self.screen("a", now, five_hour=(0, now + 17_520))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual(usage["fiveHour"], {"usedPercentage": 0.0, "resetsAt": now + 17_520})  # what it did show
        self.assertEqual(usage["sevenDay"], {"usedPercentage": 100.0, "resetsAt": week})
        self.assertEqual(usage["models"], {"Fable": {"usedPercentage": 9.0, "resetsAt": week - 60}})
        self.assertEqual(usage["screen"], {"fiveHour": {"usedPercentage": 0.0, "resetsAt": now + 17_520},
                                           "sevenDay": {"usedPercentage": 100.0, "resetsAt": week}, "observedAt": now})
        self.assertEqual(usage["observedAt"], now)
        self.assertEqual(plans.status(plans.require("a"), now), "limited")  # still full: the week hasn't reset
        self.assertEqual(self.events(None, ("plan.usage",))[-1]["data"]["usage"]["sevenDay"],
                         {"usedPercentage": 100.0, "resetsAt": week})  # and the panel is told so
        # A model's week that has reset by then goes, though the week for all models stays.
        self.screen("a", week - 30, five_hour=(0, None))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["sevenDay"]["resetsAt"], usage["models"]), (week, {}))
        # Once the week has reset too, a reading without it says nothing of it, and the plan has room.
        self.screen("a", week + 60, five_hour=(3, week + 18_000))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["sevenDay"], usage["models"], usage["screen"]["sevenDay"]), (None, {}, None))
        self.assertEqual(plans.status(plans.require("a"), week + 60), "ok")
        # Nor is a week kept that never said when it resets: nothing says when it would end.
        self.screen("b", now - 900, seven_day=(50, None))
        self.screen("b", now, five_hour=(1, now + 3600))
        self.assertIsNone(self.db.get("plans", "b")["usage"]["sevenDay"])

    def test_a_screen_kept_week_is_the_screens_own_so_a_status_line_still_makes_no_plan_full(self):   # Ruling 38
        plans, now = self.signed_in_plans(), time.time()
        week = now + 3 * 86400
        self.screen("a", now - 600, seven_day=(62, week))
        self.status_line(now - 300, seven_day=(100, week))
        self.screen("a", now, five_hour=(4, now + 3600))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual(usage["sevenDay"], {"usedPercentage": 100.0, "resetsAt": week})  # what the panel shows
        self.assertEqual(usage["screen"]["sevenDay"], {"usedPercentage": 62.0, "resetsAt": week})
        self.assertEqual(plans.status(plans.require("a"), now), "ok")

    def test_a_status_line_that_reports_no_week_keeps_the_week_it_knew_until_it_resets(self):
        now = time.time()
        week = now + 86400
        self.status_line(now - 60, five_hour=(10, now + 3600), seven_day=(70, week))
        self.status_line(now, five_hour=(11, now + 3600))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["fiveHour"]["usedPercentage"], usage["sevenDay"]),
                         (11.0, {"usedPercentage": 70.0, "resetsAt": week}))
        self.status_line(week + 1, five_hour=(1, week + 3600))
        self.assertIsNone(self.db.get("plans", "a")["usage"]["sevenDay"])

    def test_a_models_week_at_100_percent_makes_no_plan_full(self):   # Ruling 38
        # Fable used up leaves every other model working, so the plan still takes chats and moves.
        plans, now = self.signed_in_plans(), time.time()
        week = now + 3 * 86400
        self.screen("a", now - 60, five_hour=(12, now + 3600), seven_day=(64, week), Fable=(100, week))
        self.status_line(now, five_hour=(13, now + 3600), seven_day=(64, week))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual(usage["models"], {"Fable": {"usedPercentage": 100.0, "resetsAt": week}})
        self.assertFalse(ingest.is_limited(usage, now))
        self.assertEqual(ingest.limit_ends(usage, now), [])
        row = plans.require("a")
        self.assertEqual((plans.status(row, now), plans.no_room(row, now)), ("ok", None))
        Transfer(self.db, self.cfg, None, plans)._require_room("a")  # a move to it goes ahead
        # A turn that fails at a usage limit still limits it, as it always has: until the fallback, as no window for
        # all models is full.
        self.spool([self.record("StopFailure", now + 1, error="rate_limit")])
        self.ingest.poll()
        self.assertEqual(self.db.get("plans", "a")["usage"]["limitedUntil"], now + 1 + ingest.LIMIT_FALLBACK)
        self.assertEqual(plans.status(plans.require("a"), now + 2), "limited")

    def test_the_screen_at_100_percent_makes_a_plan_full_until_that_window_resets(self):   # Ruling 38
        plans, now = self.signed_in_plans(), time.time()
        resets, week = now + 3600, now + 3 * 86400
        self.screen("b", now, five_hour=(100, resets), seven_day=(40, week))
        # A status line that reads less after it doesn't lift it: only the screen and a usage limit say a plan is full.
        self.status_line(now + 60, config=self.plan_b, five_hour=(35, resets), seven_day=(40, week))
        usage = self.db.get("plans", "b")["usage"]
        self.assertEqual(usage["fiveHour"], {"usedPercentage": 35.0, "resetsAt": resets})  # what the panel shows
        self.assertTrue(ingest.is_limited(usage, now + 60))
        row = plans.require("b")
        self.assertEqual((plans.status(row, now + 60), plans.no_room(row, now + 60)), ("limited", "limited"))
        with self.assertRaises(HostError) as refused:
            Transfer(self.db, self.cfg, None, plans)._require_room("b")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         (f"Plan B has no room until {clock(resets)}.", 409))
        self.assertEqual((plans.status(row, resets + 1), ingest.is_limited(usage, resets + 1)), ("ok", False))

    def test_a_usage_limit_failure_still_limits_the_plan_until_a_full_window_resets(self):
        plans, now = self.signed_in_plans(), time.time()
        five, week = now + 1800, now + 2 * 86400
        # The status line says the five-hour window is full, which by itself makes nothing full. The failure that
        # follows bears it out, and the window says when it ends.
        self.status_line(now, five_hour=(100, five))
        self.assertEqual(plans.status(plans.require("a"), now), "ok")
        self.spool([self.record("StopFailure", now + 1, error="rate_limit")])
        self.ingest.poll()
        self.assertEqual(self.db.get("plans", "a")["usage"]["limitedUntil"], five)
        self.assertEqual(plans.status(plans.require("a"), now + 1), "limited")
        # A window only the screen read as full counts too: here the week, which the status line after it didn't report.
        self.screen("b", now - 600, seven_day=(100, week))
        self.status_line(now, config=self.plan_b, session=C1, five_hour=(30, five))
        self.spool([self.record("StopFailure", now + 1, session=C1, error="rate_limit")], config=self.plan_b)
        self.ingest.poll()
        self.assertEqual(self.db.get("plans", "b")["usage"]["limitedUntil"], week)
        # With no full window known, it counts for a while all the same.
        self.db.upsert("plans", {"id": "a", "usage": None})
        self.spool([self.record("StopFailure", now + 2, error="rate_limit")])
        self.ingest.poll()
        self.assertEqual(self.db.get("plans", "a")["usage"]["limitedUntil"], now + 2 + ingest.LIMIT_FALLBACK)

    def test_a_usage_record_an_older_host_left_still_works(self):
        # An older host kept the latest reading alone, a status line's or the screen's, with any usage limit it noted.
        plans, now = self.signed_in_plans(), time.time()
        old = {"fiveHour": {"usedPercentage": 100.0, "resetsAt": now + 3600}, "sevenDay": None,
               "observedAt": now - 60, "limitedUntil": now + 600}
        self.db.conn().execute("UPDATE plans SET usage = ? WHERE id = 'a'", (json.dumps(old),))
        row = Plans(hostdb.HostDB(self.cfg.db_path), self.cfg).require("a")  # opened afresh, by the host after it
        self.assertEqual(row["usage"], old)
        self.assertEqual(plans.status(row, now), "limited")  # the limit it noted counts until its time
        self.assertEqual(Transfer._room_at(row), now + 600)
        self.assertEqual(plans.status(row, now + 601), "ok")  # and the 100% alone, maybe a status line's, doesn't
        # Ingest and the usage probe write over it as they write over any other.
        self.status_line(now, five_hour=(40, now + 3600))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["fiveHour"]["usedPercentage"], usage["limitedUntil"], "screen" in usage),
                         (40.0, now + 600, False))
        self.screen("a", now + 1, five_hour=(41, now + 3600))
        usage = self.db.get("plans", "a")["usage"]
        self.assertEqual((usage["screen"]["fiveHour"]["usedPercentage"], usage["limitedUntil"]), (41.0, now + 600))

    def test_a_chat_relay_rested_before_its_program_ended_is_said_to_stay_as_it_is(self):   # wave G live deploy
        # Relay parked these chat windows on their 4090 record and stopped their programs, which end with "other". The
        # log said each would come back, which none does: it says what happens now. One Relay hadn't rested, as at a
        # restart of the mini, still comes back.
        t = 1795269000.0
        rows = (("parked-1", "window", "parked"), ("stopped-1", "server", "stopped"), ("told-1", "window", "idle"))
        for sid, remote, state in rows:
            self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": "/x", "state": state, "remote": remote,
                                        "created": 1.0, "updated": 1.0})
        for sid, remote, _ in rows:
            self.spool([self.record("SessionEnd", t, session=sid, reason="other")],
                       relay=sid if remote == "window" else None)
        with self.assertLogs("relay.host", "INFO") as logged:
            self.ingest.poll()
        said = [line.split("relay.host:", 1)[1] for line in logged.output]
        self.assertEqual(said, ["ingest: parked-1 ended (other): it was parked, so it stays parked",
                                "ingest: stopped-1 ended (other): it was stopped, so it stays stopped",
                                "ingest: told-1 ended (other): it was told to end, so it comes back once its program "
                                "has gone"])
        self.assertEqual([(self.state_of(sid), self.db.get("sessions", sid)["ended"]) for sid, _, _ in rows],
                         [("parked", None), ("stopped", None), ("idle", None)])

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

UPLOAD = "/Users/charlesliu/Library/Application Support/Claude Relay/profiles/b/uploads/b92990ec-adb2-5b81-9261-77289573a0dd"


class TitleTests(unittest.TestCase):
    """A chat's title is its first prompt, without the @-mentions of files Claude's apps put at its start."""

    def test_a_quoted_upload_mention_with_spaces_is_dropped_and_the_text_after_it_titles_the_chat(self):
        prompt = f'@"{UPLOAD}/4c888deb-Pathlete_Bryce_Call_Priorities.docx" I sent this message to Tyler. Help me plan.'
        self.assertEqual(ingest.cut_title(prompt), "I sent this message to Tyler. Help me plan.")

    def test_an_unquoted_mention_is_dropped_too(self):
        self.assertEqual(ingest.cut_title("@/tmp/notes.txt summarize this\nplease"), "summarize this")

    def test_a_prompt_of_only_a_mention_is_titled_by_the_files_name_without_the_uploads_prefix(self):
        self.assertEqual(ingest.cut_title(f'@"{UPLOAD}/4c888deb-Pathlete_Bryce_Call_Priorities.docx"\n'),
                         "Pathlete_Bryce_Call_Priorities.docx")
        # Not an upload: the whole base name stays, 8 hex characters and all.
        self.assertEqual(ingest.cut_title("@/Users/c/Desktop/4c888deb-report.pdf"), "4c888deb-report.pdf")
        self.assertEqual(ingest.cut_title('@"/Users/c/My Files/deadbeef-x.txt"'), "deadbeef-x.txt")

    def test_several_leading_mentions_are_all_dropped_and_the_first_names_a_prompt_of_only_mentions(self):
        self.assertEqual(ingest.cut_title(f'@"{UPLOAD}/4c888deb-a b.docx" @/tmp/two.txt\n@three.md compare them'),
                         "compare them")
        self.assertEqual(ingest.cut_title(f'@"{UPLOAD}/4c888deb-a b.docx" @/tmp/two.txt'), "a b.docx")

    def test_an_at_sign_that_does_not_start_the_prompt_stays(self):
        self.assertEqual(ingest.cut_title("mail me at a@b.com"), "mail me at a@b.com")
        self.assertEqual(ingest.cut_title("read this @/tmp/x.txt"), "read this @/tmp/x.txt")
        self.assertEqual(ingest.cut_title("@ alone"), "@ alone")

    def test_a_long_prompt_after_a_mention_is_cut_as_before(self):
        title = ingest.cut_title("@/tmp/x.txt " + "word " * 40)
        self.assertEqual((len(title), title[-1]), (60, "\u2026"))

    def test_a_mention_cut_off_before_its_closing_quote_leaves_nothing_to_title_by(self):
        self.assertEqual(ingest.cut_title('@"/Users/charlesliu/Library/Application Support/Claude Rela'), "")

    def test_a_titles_first_prompt_comes_from_the_hook_without_the_mention(self):
        self.assertEqual(ingest.readable_title(f'@"{UPLOAD}/4c888deb-x.docx" Plan it\nmore'), "Plan it\nmore")


FRAGMENT = '@"/Users/charlesliu/Library/Application Support/Claude Rela\u2026'  # chat b92990ec's stored title
ASKED = f'@"{UPLOAD}/4c888deb-Pathlete_Bryce_Call_Priorities.docx" I sent this message to Tyler. Help me plan and then we\'ll build out the stuff for this.'


def write_transcript(path, prompt):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "summary", "summary": "x"},
             {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>"}},
             {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}},
             {"type": "user", "message": {"role": "user", "content": "a later prompt"}}]
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")


class RepairTests(unittest.TestCase):
    """A title stored before titles were read without file mentions is made again from the transcript at startup."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = config.HostConfig(self.tmp).ensure()
        self.db = hostdb.HostDB(self.cfg.db_path)

    def chat(self, sid, title, prompt=None):
        transcript = self.tmp / "t" / f"{sid}.jsonl"
        if prompt is not None:
            write_transcript(transcript, prompt)
        self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": "/Users/charles/Developer/gleam", "title": title,
                                    "state": "parked", "created": 1.0, "updated": 1.0, "transcript": str(transcript)})

    def title(self, sid):
        return self.db.get("sessions", sid)["title"]

    def test_first_prompt_reads_the_first_user_message_of_the_transcript(self):
        write_transcript(self.tmp / "p.jsonl", ASKED)
        self.assertEqual(transcripts.first_prompt(str(self.tmp / "p.jsonl")), ASKED)
        self.assertEqual(transcripts.first_prompt(str(self.tmp / "missing.jsonl")), "")
        self.assertEqual(transcripts.first_prompt(None), "")

    def test_a_title_cut_inside_a_mention_is_made_again_from_the_transcript_and_every_screen_is_told(self):
        self.chat("b92990ec", FRAGMENT, ASKED)
        self.chat("plain", "Fix the login", "Fix the login page")
        self.assertEqual(transcripts.repair_titles(self.db), ["b92990ec"])
        self.assertEqual(self.title("b92990ec"), "I sent this message to Tyler. Help me plan and then we'll b\u2026")
        (event,) = [e for e in self.db.events_after(0, 100) if e["type"] == "session.updated"]
        self.assertEqual((event["session"], event["data"]["session"]["title"]), ("b92990ec", self.title("b92990ec")))
        self.assertEqual(self.title("plain"), "Fix the login")
        self.assertEqual(transcripts.repair_titles(self.db), [])  # once

    def test_a_title_with_no_transcript_to_read_keeps_what_it_says_past_its_mentions_or_goes(self):
        self.chat("gone", FRAGMENT)
        self.chat("past", f'@"{UPLOAD}/4c888deb-x.docx" Help me plan\u2026')
        self.chat("only", f'@"{UPLOAD}/4c888deb-Pathlete.docx"')
        transcripts.repair_titles(self.db)
        self.assertEqual((self.title("gone"), self.title("past"), self.title("only")),
                         (None, "Help me plan\u2026", "Pathlete.docx"))

    def test_a_row_that_cannot_be_repaired_leaves_the_others_repaired_and_startup_going(self):
        for sid in ("one", "two", "three"):
            self.chat(sid, FRAGMENT, ASKED)
        real = hostdb.update_session

        def update(db, sid, **fields):
            if sid == "two":
                raise sqlite3.OperationalError("disk I/O error: " + FRAGMENT)
            return real(db, sid, **fields)

        with mock.patch.object(transcripts, "update_session", side_effect=update):
            with self.assertLogs("relay.host", "WARNING") as logged:
                self.assertEqual(transcripts.repair_titles(self.db), ["one", "three"])
        self.assertEqual([self.title(sid) is not None and self.title(sid)[0] != "@" for sid in ("one", "two", "three")],
                         [True, False, True])
        (line,) = logged.output
        self.assertIn("two", line)
        self.assertIn("OperationalError", line)
        self.assertNotIn("Application Support", line)  # never the title's text

    def test_the_real_fragment_reads_as_nothing_through_every_title(self):
        self.chat("b92990ec", FRAGMENT, ASKED)
        row = self.db.get("sessions", "b92990ec")
        self.assertIsNone(hostdb.session_object(row)["title"])
        self.assertEqual(notices.chat_name(row), "gleam")
        # A chat brought back is named by the transcript's first prompt, not left unnamed.
        self.assertEqual(sessions.chat_name(row), "I sent this message to Tyler. Help me plan and then we'll\u2026")
        self.assertIsNone(sessions.chat_name(dict(row, transcript=None)))

    def test_an_unquoted_mention_cut_by_the_limit_is_not_a_file_name(self):
        self.assertEqual(titles.readable_title("@/Users/charlesliu/Library/Application_Support/Claude_Relay/prof\u2026"),
                         "")
        self.assertEqual(titles.readable_title("@/tmp/short.txt"), "short.txt")


if __name__ == "__main__":
    unittest.main()
