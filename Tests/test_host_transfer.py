import json
import os
from pathlib import Path
import shutil
import sys
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import overlay  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.sessions import Sessions  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.transfer import CONTINUE, Transfer  # noqa: E402

FUTURE = time.time() + 3 * 3600


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class TransferTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
        overlay.write_overlay(self.cfg)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan_id, label in (("a", "Plan A"), ("b", "Plan B"), ("c", "Plan C")):
            self.plans.add(plan_id, label)
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}@example.com")
        self.plans.refresh()
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans)
        self.sessions.settle = 0.2
        self.ingest = Ingest(self.db, self.cfg)
        self.transfer = Transfer(self.db, self.cfg, self.sessions, self.plans, sync=self.ingest.poll)
        self.ingest.on_limit = self.transfer.on_limit
        self.project = self.cfg.test_tmp / "projects" / "gleam"
        self.project.mkdir(parents=True)

    def pump(self):
        self.ingest.poll()
        self.sessions.deliver()

    def wait(self, condition, message, timeout=15.0):
        def check():
            self.pump()
            return condition()
        return host_fakes.wait_until(check, timeout=timeout, message=message)

    def state(self, sid):
        return self.db.get("sessions", sid)["state"]

    def events(self, *types):
        return [e for e in self.db.events_after(0, 100000) if not types or e["type"] in types]

    def launches(self, sid, count=None):
        """The fake's launch lines for a session, waiting until there are `count` of them: a program the host has
        just started writes its line a moment later."""
        found = lambda: [c for c in host_fakes.calls(self.cfg, "session") if c["session"] == sid]
        if count is not None:
            host_fakes.wait_until(lambda: len(found()) >= count, message=f"{sid} wasn't started {count} times")
        return found()

    def two_sessions(self):
        """One idle session, and one in the middle of a turn."""
        host_fakes.set_mode(self.cfg, hold_turn=True)
        idle = self.sessions.create(self.project)
        busy = self.sessions.create(self.project)
        self.wait(lambda: self.state(idle) == "idle" and self.state(busy) == "idle", "sessions never started")
        self.sessions.queue_prompt(busy, "p-work", "Fix the coupon bug")
        self.wait(lambda: self.state(busy) == "running", "the busy session never started its turn")
        return idle, busy

    def test_transfer_moves_every_session_and_continues_the_running_ones(self):
        idle, busy = self.two_sessions()
        result = self.transfer.run("b", "button")
        self.assertEqual((result["target"], result["phase"]), ("b", "done"))
        self.assertEqual(self.plans.current(), "b")
        for sid in (idle, busy):
            with self.subTest(sid=sid):
                first, second = self.launches(sid, 2)
                self.assertEqual(second["argv"][:2], ["--resume", sid])
                self.assertEqual(second["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
                self.assertEqual(self.db.get("sessions", sid)["plan"], "b")
        # Only the session that was mid-turn gets the continue message, once it's back.
        self.wait(lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")][-1:] == [CONTINUE],
                  "the continue message never arrived")
        texts = [(c["env"]["RELAY_SESSION"], c["text"]) for c in host_fakes.calls(self.cfg, "prompt")]
        self.assertEqual(texts, [(busy, "Fix the coupon bug"), (busy, CONTINUE)])
        moved = [(e["session"], e["data"]) for e in self.events("session.moved")]
        self.assertEqual(sorted(moved), sorted([(idle, {"from": "a", "to": "b", "reason": "transfer"}),
                                                (busy, {"from": "a", "to": "b", "reason": "transfer"})]))
        order = [e["type"] for e in self.events("transfer", "session.moved", "notice") if e["session"] is None
                 or e["type"] == "session.moved"]
        self.assertEqual(order, ["transfer", "session.moved", "session.moved", "notice", "transfer"])
        phases = [e["data"] for e in self.events("transfer")]
        self.assertEqual([(p["phase"], p["reason"], p["target"]) for p in phases],
                         [("started", "button", "b"), ("done", "button", "b")])
        notice = [e["data"] for e in self.events("notice") if e["session"] is None][-1]
        self.assertEqual(notice, {"text": "Moved to Plan B", "level": "info"})
        journal = self.db.get("transfers", result["id"])
        self.assertEqual(journal["phase"], "done")
        self.assertIsNotNone(journal["finished"])
        self.assertEqual({s["id"]: s["state"] for s in journal["data"]["sessions"]}, {idle: "idle", busy: "running"})

    def test_no_two_processes_run_one_session(self):
        idle, busy = self.two_sessions()
        old = {sid: self.db.get("sessions", sid)["pid"] for sid in (idle, busy)}
        real_stop = self.sessions.stop
        # The busy session's program won't stop: it must not be started again on top of it.
        with mock.patch.object(self.sessions, "stop", side_effect=lambda sid, **kw: False if sid == busy
                               else real_stop(sid, **kw)):
            result = self.transfer.run("b", "button")
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(result["failed"], [busy])
        self.assertEqual(len(self.launches(busy)), 1)
        self.assertTrue(alive(old[busy]))
        self.assertFalse(alive(old[idle]))
        self.assertEqual(self.db.get("sessions", busy)["plan"], "a")
        self.assertEqual(self.plans.plan_object(self.db.get("plans", "b"))["status"], "cooling")
        notices = [e["data"] for e in self.events("notice") if e["session"] is None]
        self.assertEqual(notices[-1]["level"], "warn")
        # A normal transfer afterwards: each session ends with exactly one live program.
        self.transfer.run("c", "button")
        for sid, launched in ((idle, 3), (busy, 2)):
            with self.subTest(sid=sid):
                pids = [c["pid"] for c in self.launches(sid, launched)]
                self.assertEqual([alive(p) for p in pids].count(True), 1)
                self.assertEqual(self.db.get("sessions", sid)["pid"], [p for p in pids if alive(p)][0])

    def test_recover_finishes_a_half_done_transfer(self):
        idle, busy = self.two_sessions()
        # The host dies just after starting the first session's new program, before the journal says so.
        real_resume = self.sessions.resume

        def crash_after_starting(sid, plan=None):
            real_resume(sid, plan)
            raise KeyboardInterrupt("host killed")
        with mock.patch.object(self.sessions, "resume", side_effect=crash_after_starting):
            with self.assertRaises(KeyboardInterrupt):
                self.transfer.run("b", "button")
        (journal,) = self.db.rows("transfers")
        self.assertIsNone(journal["finished"])
        self.assertEqual(self.sessions.deliver(), [])  # nothing is pasted while a transfer is unfinished
        # The restarted host finishes it, and running recover again changes nothing.
        restarted = Transfer(self.db, self.cfg, self.sessions, self.plans)
        restarted.recover()
        restarted.recover()
        journal = self.db.get("transfers", journal["id"])
        self.assertEqual(journal["phase"], "done")
        self.assertEqual(self.plans.current(), "b")
        time.sleep(0.5)  # a program started twice would have logged its launch by now
        for sid in (idle, busy):
            with self.subTest(sid=sid):
                self.assertEqual([c["argv"][0] for c in self.launches(sid, 2)], ["--session-id", "--resume"])
                self.assertEqual(self.db.get("sessions", sid)["plan"], "b")
        continues = [p for p in self.db.rows("prompts") if p["text"] == CONTINUE]
        self.assertEqual([p["session"] for p in continues], [busy])
        self.assertEqual(len(self.events("session.moved")), 2)

    def test_auto_transfer_picks_the_next_plan_with_room(self):
        sid = self.sessions.create(self.project)
        self.wait(lambda: self.state(sid) == "idle", "the session never started")
        self.db.upsert("plans", {"id": "b", "usage": {"fiveHour": {"usedPercentage": 100.0, "resetsAt": FUTURE},
                                                       "sevenDay": None, "observedAt": time.time()}})
        self.assertIsNone(self.transfer.on_limit("c", "rate_limit"))  # not the current plan
        self.db.upsert("plans", {"id": "a", "usage": {"fiveHour": {"usedPercentage": 100.0, "resetsAt": FUTURE},
                                                       "sevenDay": None, "observedAt": time.time()}})
        # A rate_limit failure on the current plan, as Claude Code's StopFailure hook reports it.
        record = {"t": time.time(), "event": "StopFailure", "relay": sid, "config": str(self.cfg.plan_dir("a")),
                  "data": {"session_id": sid, "hook_event_name": "StopFailure", "error": "rate_limit"}}
        with open(self.cfg.spool / f"{sid}.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")
        self.ingest.poll()
        self.assertEqual(self.plans.current(), "c")  # b is limited, so c
        (journal,) = self.db.rows("transfers")
        self.assertEqual((journal["target"], journal["phase"], journal["data"]["reason"]), ("c", "done", "limit"))
        self.assertEqual([e["data"] for e in self.events("session.moved")],
                         [{"from": "a", "to": "c", "reason": "limit"}])
        notice = [e["data"]["text"] for e in self.events("notice") if e["session"] is None][-1]
        self.assertEqual(notice, "Moved to Plan C · Plan A resets " + time.strftime("%-I:%M %p",
                                                                                     time.localtime(FUTURE)))
        self.assertEqual(self.launches(sid, 2)[-1]["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("c")))

    def test_auto_transfer_off_does_nothing(self):
        sid = self.sessions.create(self.project)
        self.wait(lambda: self.state(sid) == "idle", "the session never started")
        self.db.set_setting("auto_transfer", False)
        self.assertIsNone(self.transfer.on_limit("a", "rate_limit"))
        self.assertEqual((self.plans.current(), self.db.rows("transfers")), ("a", []))
        self.assertEqual(len(self.launches(sid)), 1)
        # On, but every other plan is limited: nothing moves, and you're told once.
        self.db.set_setting("auto_transfer", True)
        for plan_id in ("b", "c"):
            self.db.upsert("plans", {"id": plan_id, "usage": {"fiveHour": None, "sevenDay": {
                "usedPercentage": 100.0, "resetsAt": FUTURE}, "observedAt": time.time()}})
        self.assertIsNone(self.transfer.on_limit("a", "rate_limit"))
        self.assertIsNone(self.transfer.on_limit("a", "usage"))
        self.assertEqual(self.db.rows("transfers"), [])
        waiting = [e["data"] for e in self.events("notice") if e["session"] is None]
        self.assertEqual(len(waiting), 1)
        self.assertEqual(waiting[0]["level"], "warn")
        self.assertTrue(waiting[0]["text"].startswith("Every plan is limited"))


if __name__ == "__main__":
    unittest.main()
