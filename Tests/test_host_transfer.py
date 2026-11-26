import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError, overlay  # noqa: E402
from Host.db import HostDB, set_state  # noqa: E402
from Host.folders import Folders  # noqa: E402
from Host.ingest import Ingest  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.servers import Servers  # noqa: E402
from Host.sessions import Sessions, exclusive  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.daemon import HostApp  # noqa: E402
from Host.transfer import CONTINUE, Transfer, clock  # noqa: E402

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
        overlay.write_rc_settings(self.cfg)
        self.tmux = HostTmux(self.cfg)
        self.plans = Plans(self.db, self.cfg, self.tmux)
        for plan_id, label in (("a", "Plan A"), ("b", "Plan B"), ("c", "Plan C")):
            self.plans.add(plan_id, label)
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}@example.com")
        self.plans.refresh()
        self.sessions = Sessions(self.db, self.cfg, self.tmux, self.plans)
        self.sessions.settle = 0.2
        self.ingest = Ingest(self.db, self.cfg)
        self.folders = Folders(self.db, self.cfg)  # none served until a test adds one
        self.servers = Servers(self.db, self.cfg, self.tmux, self.plans, self.folders)
        self.transfer = Transfer(self.db, self.cfg, self.sessions, self.plans, servers=self.servers,
                                 sync=self.ingest.poll)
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

    def serve(self, name="relay"):
        """A folder served under plan a, its server ready."""
        folder = self.cfg.test_tmp / "projects" / name
        folder.mkdir(parents=True, exist_ok=True)
        self.folders.add(str(folder))
        self.servers.start_all("a")
        self.wait_served("a")
        return folder

    def wait_served(self, plan_id):
        config = str(self.cfg.plan_dir(plan_id))

        def served():
            self.servers.check()  # it answers each plan's first "Enable Remote Control?"
            started = [c for c in host_fakes.calls(self.cfg, "rc-server") if c["env"]["CLAUDE_CONFIG_DIR"] == config]
            return started and all(s["state"] == "serving" for s in self.servers.states())
        host_fakes.wait_until(served, timeout=15, message=f"the folders were never served under plan {plan_id}")

    def server_starts(self):
        """The plan folder of each server start, in order."""
        return [c["env"]["CLAUDE_CONFIG_DIR"] for c in host_fakes.calls(self.cfg, "rc-start")]

    def adopt(self, sid, folder, t, *hooks):
        """A chat the folder's server started at t, adopted from its SessionStart hook as ingest does, then the hook
        events it sent after that."""
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.touch()
        records = [{"t": t, "event": "SessionStart", "data": {"session_id": sid, "cwd": str(folder),
                                                               "transcript_path": str(transcript),
                                                               "source": "startup"}}]
        records += [{"t": t + 1, "event": event, "data": dict(session_id=sid, hook_event_name=event, **data)}
                    for event, data in hooks]
        with open(self.cfg.spool / f"{sid}.jsonl", "a") as stream:
            for record in records:
                stream.write(json.dumps(dict(record, relay=None, config=str(self.cfg.plan_dir("a")))) + "\n")
        self.ingest.poll()
        self.assertEqual(self.db.get("sessions", sid)["remote"], "server")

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
        result = self.transfer.run("b")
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
            result = self.transfer.run("b")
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
        self.transfer.run("c")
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
                self.transfer.run("b")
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

    def test_a_limit_marks_the_plan_and_moves_nothing(self):
        # The whole host, as the daemon runs it: you move sessions yourself, never Relay.
        app = HostApp(self.cfg)
        sid = app.sessions.create(self.project)
        host_fakes.wait_until(lambda: (app.tick(), app.db.get("sessions", sid)["state"] == "idle")[1],
                              timeout=15.0, message="the session never started")
        record = {"t": time.time(), "event": "StopFailure", "relay": sid, "config": str(self.cfg.plan_dir("a")),
                  "data": {"session_id": sid, "hook_event_name": "StopFailure", "error": "rate_limit"}}
        with open(self.cfg.spool / f"{sid}.jsonl", "a") as f:
            f.write(json.dumps(record) + "\n")
        for _ in range(3):
            app.tick()
        self.assertEqual(app.plans.status(app.plans.get("a")), "limited")
        self.assertEqual((app.plans.current(), app.db.get("sessions", sid)["plan"]), ("a", "a"))
        self.assertEqual(app.db.rows("transfers"), [])
        self.assertEqual(len(self.launches(sid)), 1)

    # Remote Control

    def test_a_move_restarts_the_servers_and_carries_recent_chats(self):
        folder = self.serve()
        now = time.time()
        self.adopt("recent", folder, now - 3600)
        self.adopt("old", folder, now - 2 * 86400)
        result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"]), ("done", ["recent"]))
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)  # plan a's server, and its chats with it
        self.wait_served("b")
        self.assertEqual(host_fakes.calls(self.cfg, "rc-server")[-1]["env"]["CLAUDE_CONFIG_DIR"],
                         str(self.cfg.plan_dir("b")))
        # The recent chat carries on in a window of its own, in Remote Control under plan b.
        self.launches("recent", 1)
        (launch,) = [c for c in host_fakes.calls(self.cfg, "session") if c["argv"][:2] == ["--resume", "recent"]]
        self.assertEqual(launch["argv"], ["--resume", "recent", "--remote-control", "--permission-mode",
                                          "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        self.assertEqual((launch["env"]["CLAUDE_CONFIG_DIR"], launch["env"]["RELAY_SESSION"]),
                         (str(self.cfg.plan_dir("b")), "recent"))
        self.assertEqual(Path(launch["cwd"]).resolve(), folder.resolve())
        recent = self.db.get("sessions", "recent")
        self.assertEqual((recent["remote"], recent["plan"]), ("window", "b"))
        self.wait(lambda: self.state("recent") == "idle", "the moved chat never started")
        # The one from two days ago ended with its server and stays on disk, where Resume can bring it back.
        self.assertFalse([c for c in host_fakes.calls(self.cfg, "session") if "old" in c["argv"]])
        old = self.db.get("sessions", "old")
        self.assertEqual((old["state"], old["remote"], old["plan"]), ("parked", "server", "a"))
        moved = [(e["session"], e["data"]) for e in self.events("session.moved")]
        self.assertEqual(moved, [("recent", {"from": "a", "to": "b", "reason": "transfer"})])
        self.sessions.resume("old")  # python3 -m Host resume
        (again,) = self.launches("old", 1)
        self.assertEqual((again["argv"][:3], again["env"]["CLAUDE_CONFIG_DIR"]),
                         (["--resume", "old", "--remote-control"], str(self.cfg.plan_dir("b"))))

    def test_a_move_to_a_plan_without_room_stops_nothing(self):   # Review Focus 3
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        sid = self.sessions.create(self.project)
        self.wait(lambda: self.state(sid) == "idle", "the session never started")
        host_fakes.sign_in(self.cfg, "b", loggedIn=False)
        self.plans.refresh()
        with self.assertRaises(HostError) as refused:
            self.transfer.run("b")
        self.assertEqual((str(refused.exception), refused.exception.status), ("Plan B is signed out.", 409))
        host_fakes.sign_in(self.cfg, "b")
        self.plans.refresh()
        self.db.upsert("plans", {"id": "b", "usage": {"fiveHour": {"usedPercentage": 100.0, "resetsAt": FUTURE},
                                                      "sevenDay": None, "observedAt": time.time()}})
        with self.assertRaises(HostError) as refused:
            self.transfer.run("b")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         (f"Plan B has no room until {clock(FUTURE)}.", 409))
        self.assertEqual(host_fakes.calls(self.cfg, "rc-stop"), [])
        self.assertEqual(self.db.rows("transfers"), [])
        self.assertEqual((self.plans.current(), self.state(sid), self.state("recent")), ("a", "idle", "idle"))
        self.assertTrue(self.tmux.alive(sid))
        self.assertEqual(len(self.launches(sid)), 1)

    def test_a_chat_that_was_mid_turn_continues_once_after_the_move(self):
        folder = self.serve()
        self.adopt("busy", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        self.adopt("calm", folder, time.time() - 60)
        self.assertEqual((self.state("busy"), self.state("calm")), ("running", "idle"))
        result = self.transfer.run("b")
        self.assertEqual(sorted(result["moved"]), ["busy", "calm"])
        (launch,) = self.launches("busy", 1)
        self.assertEqual(launch["argv"][:3], ["--resume", "busy", "--remote-control"])
        self.wait(lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")] == [CONTINUE],
                  "the continue message never arrived")
        self.transfer.recover()
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        texts = [(c["env"]["RELAY_SESSION"], c["text"]) for c in host_fakes.calls(self.cfg, "prompt")]
        self.assertEqual(texts, [("busy", CONTINUE)])
        self.assertEqual([p["session"] for p in self.db.rows("prompts") if p["text"] == CONTINUE], ["busy"])

    def test_a_chat_whose_server_wouldnt_stop_is_left_where_it_runs(self):
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        with mock.patch.object(self.servers, "stop_all", return_value=["relay"]), \
                self.assertLogs("relay.host", "WARNING") as logged:
            result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["failed"]), ("failed", ["recent"]))
        self.assertIn("the servers for relay wouldn't stop", logged.output[0])
        time.sleep(0.5)  # a chat started on top of its old program would have logged its launch by now
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])
        recent = self.db.get("sessions", "recent")
        self.assertEqual((recent["state"], recent["remote"], recent["plan"]), ("idle", "server", "a"))
        notice = [e["data"] for e in self.events("notice") if e["session"] is None][-1]
        self.assertEqual(notice, {"text": "Moved to Plan B · 1 session couldn't move: Its server wouldn't stop.",
                                  "level": "warn"})

    def test_chat_windows_stop_and_only_the_last_days_come_back(self):
        folder = self.serve()
        for sid in ("fresh", "aged"):
            self.adopt(sid, folder, time.time() - 60)
            set_state(self.db, sid, "parked")  # its server ended it
            self.sessions.resume(sid)  # by hand, as python3 -m Host resume does
        self.wait(lambda: self.state("fresh") == "idle" and self.state("aged") == "idle",
                  "the chat windows never started")
        pids = {sid: self.db.get("sessions", sid)["pid"] for sid in ("fresh", "aged")}
        self.db.upsert("sessions", {"id": "aged", "updated": time.time() - 2 * 86400})
        result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"]), ("done", ["fresh"]))
        self.assertEqual((alive(pids["fresh"]), alive(pids["aged"])), (False, False))
        first, second = self.launches("fresh", 2)
        self.assertEqual((first["env"]["CLAUDE_CONFIG_DIR"], second["env"]["CLAUDE_CONFIG_DIR"]),
                         (str(self.cfg.plan_dir("a")), str(self.cfg.plan_dir("b"))))
        self.assertIn("--remote-control", second["argv"])
        time.sleep(0.5)  # a window started again would have logged its launch by now
        self.assertEqual(len(self.launches("aged")), 1)
        aged = self.db.get("sessions", "aged")
        self.assertEqual((aged["state"], aged["plan"], aged["remote"]), ("parked", "a", "window"))

    def test_recover_never_starts_a_moved_chat_twice(self):
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        real_resume = self.sessions.resume_remote

        def crash_after_starting(sid, plan_id):
            real_resume(sid, plan_id)
            raise KeyboardInterrupt("host killed")
        with mock.patch.object(self.sessions, "resume_remote", side_effect=crash_after_starting):
            with self.assertRaises(KeyboardInterrupt):
                self.transfer.run("b")
        # The restarted host knows nothing of the servers still running in tmux, and finishes the journal.
        restarted = Transfer(self.db, self.cfg, self.sessions, self.plans,
                             servers=Servers(self.db, self.cfg, self.tmux, self.plans, self.folders))
        restarted.recover()
        restarted.recover()
        (journal,) = self.db.rows("transfers")
        self.assertEqual(journal["phase"], "done")
        time.sleep(0.5)  # a program started twice would have logged its launch by now
        self.assertEqual(len(self.launches("recent", 1)), 1)
        self.assertEqual(self.db.get("sessions", "recent")["plan"], "b")
        self.assertEqual(self.server_starts(), [str(self.cfg.plan_dir(p)) for p in ("a", "b")])


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class DaemonMoveTests(unittest.TestCase):
    """Moves made while the daemon runs: from the app, on a thread of the daemon's own, and from the command line."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.daemon = HostApp(self.cfg)
        for plan_id in ("a", "b"):
            self.daemon.plans.add(plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id)
        folder = self.cfg.projects_root / "relay"
        folder.mkdir(parents=True)
        self.daemon.folders.add(str(folder))
        self.daemon.startup()
        self.served("a")

    def check(self):
        """The daemon's next look at its servers."""
        self.daemon._last["check"] = 0.0
        self.daemon.tick()

    def starts(self, kind="rc-start"):
        return [c["env"]["CLAUDE_CONFIG_DIR"] for c in host_fakes.calls(self.cfg, kind)]

    def served(self, plan_id):
        config = str(self.cfg.plan_dir(plan_id))

        def serving():
            self.check()  # it answers each plan's first "Enable Remote Control?"
            return (self.daemon.servers.states()[0]["state"] == "serving" and self.starts()[-1:] == [config]
                    and self.starts("rc-server")[-1:] == [config])
        host_fakes.wait_until(serving, timeout=15, message=f"the folder was never served under plan {plan_id}")

    def checking_midway(self, app):
        """The daemon's check comes round in the middle of the app's move, after the servers stopped, on the daemon's
        own thread."""
        switch = app.plans.set_current

        def check_then_switch(plan_id):
            daemon = threading.Thread(target=self.check)
            daemon.start()
            daemon.join()
            switch(plan_id)
        return mock.patch.object(app.plans, "set_current", side_effect=check_then_switch)

    def test_the_daemon_leaves_the_servers_to_a_move(self):
        with self.checking_midway(self.daemon):
            self.assertEqual(self.daemon.transfer.run("b")["phase"], "done")
        self.served("b")
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir(p)) for p in ("a", "b")])

    def test_a_move_from_the_command_line_hands_the_servers_to_the_daemon(self):
        cli = HostApp(self.cfg)  # python3 -m Host transfer b, beside the running daemon
        with self.checking_midway(cli):
            self.assertEqual(cli.transfer.run("b")["phase"], "done")
        self.served("b")
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir(p)) for p in ("a", "b")])
        self.assertEqual(self.daemon.servers.plan_id, "b")

    def test_a_move_cut_short_on_the_command_line_is_finished_by_the_daemon(self):
        cli = HostApp(self.cfg)  # python3 -m Host transfer b, stopped by Ctrl-C after the servers stopped
        with mock.patch.object(cli.plans, "set_current", side_effect=KeyboardInterrupt("ctrl-c")):
            with self.assertRaises(KeyboardInterrupt):
                cli.transfer.run("b")
        self.assertEqual([journal["phase"] for journal in self.daemon.transfer.unfinished()], ["switching"])
        self.served("b")
        self.assertEqual((self.daemon.transfer.unfinished(), self.daemon.plans.current()), ([], "b"))
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir(p)) for p in ("a", "b")])

    def test_the_daemon_stands_aside_while_a_move_holds_the_lock(self):
        # A move on another thread, or in another process, before its journal is written.
        holding, done = threading.Event(), threading.Event()

        def move():
            with exclusive(self.cfg):
                holding.set()
                done.wait(10)
        thread = threading.Thread(target=move)
        thread.start()
        try:
            holding.wait(5)
            self.daemon.tmux.kill_window("rc-relay")  # the move has stopped the server
            self.check()
            self.assertNotIn("rc-relay", self.daemon.tmux.windows())
        finally:
            done.set()
            thread.join()
        self.check()
        self.assertIn("rc-relay", self.daemon.tmux.windows())


if __name__ == "__main__":
    unittest.main()
