import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.tmux_session import Tmux  # noqa: E402
from Host import HostError, daemon, hook, overlay, processes, servers, transcripts  # noqa: E402
from Host import sessions as host_sessions  # noqa: E402
from Host.db import HostDB, LIVE_STATES, set_state  # noqa: E402
from Host.folders import Folders  # noqa: E402
from Host.ingest import CONTINUE_BACKGROUND, Ingest  # noqa: E402
from Host.plans import Plans, claude_command  # noqa: E402
from Host.servers import Servers  # noqa: E402
from Host.sessions import CONTINUE, Sessions, exclusive  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402
from Host.daemon import REFRESH_SECONDS, HostApp  # noqa: E402
from Host.transfer import Transfer, clock  # noqa: E402
from Host.transcripts import turn_stopped  # noqa: E402
from Host.usage_probe import UsageProbe  # noqa: E402

FUTURE = time.time() + 3 * 3600


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def spool_chat(cfg, sid, folder, t, *hooks, model=None, replied=True):
    """The hooks of a chat the folder's server started under plan a at t, as they reach the spool: its SessionStart,
    then each (event, data) a second later. Its transcript holds what Claude Code had written by then: each prompt a
    UserPromptSubmit reports and, with `replied`, the first block of Claude's reply to it."""
    transcript = cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.touch()
    start = {"session_id": sid, "cwd": str(folder), "transcript_path": str(transcript), "source": "startup"}
    if model:
        start["model"] = model
    records = [{"t": t, "event": "SessionStart", "data": start}]
    records += [{"t": t + 1, "event": event, "data": dict(session_id=sid, hook_event_name=event, **data)}
                for event, data in hooks]
    for event, data in hooks:
        if event == "UserPromptSubmit":
            host_fakes.begin_turn(transcript, data["prompt"], replied=replied, at=t + 1)
    with open(cfg.spool / f"{sid}.jsonl", "a") as stream:
        for record in records:
            stream.write(json.dumps(dict(record, relay=None, config=str(cfg.plan_dir("a")))) + "\n")


def spool_chat_hook(cfg, sid, event, **data):
    """One more hook event of a chat the folder's server started under plan a, as it reaches the spool now."""
    record = {"t": time.time(), "event": event, "relay": None, "config": str(cfg.plan_dir("a")),
              "data": dict(session_id=sid, hook_event_name=event, **data)}
    with open(cfg.spool / f"{sid}.jsonl", "a") as stream:
        stream.write(json.dumps(record) + "\n")


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class TransferTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.db_path)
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

    def adopt(self, sid, folder, t, *hooks, model=None, replied=True):
        """A chat the folder's server started at t, adopted from its SessionStart hook as ingest does, then the hook
        events it sent after that (spool_chat)."""
        spool_chat(self.cfg, sid, folder, t, *hooks, model=model, replied=replied)
        self.ingest.poll()
        self.assertEqual(self.db.get("sessions", sid)["remote"], "server")

    def two_sessions(self):
        """Two chats in windows of their own: one idle, and one in the middle of a turn."""
        host_fakes.set_mode(self.cfg, hold_turn=True)
        idle = host_fakes.chat_window(self.sessions, self.project)
        busy = host_fakes.chat_window(self.sessions, self.project)
        self.wait(lambda: self.state(idle) == "idle" and self.state(busy) == "idle", "sessions never started")
        self.tmux.paste(busy, "Fix the coupon bug")  # from Charles's phone
        self.tmux.enter(busy)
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

    def test_a_host_that_dies_as_a_move_ends_leaves_it_to_be_finished_once(self):   # E9 (hunt 2B m2)
        add_event = self.db.add_event

        def die_at_the_end(session, type, data, t=None):
            if type == "transfer" and data.get("phase") == "done":
                raise KeyboardInterrupt("host killed")  # as it stores the move's end
            return add_event(session, type, data, t)
        with mock.patch.object(self.db, "add_event", side_effect=die_at_the_end):
            with self.assertRaises(KeyboardInterrupt):
                self.transfer.run("b")
        # Nothing of the end was stored: the journal is still open, and screens still see the move under way.
        self.assertEqual(len(self.transfer.unfinished()), 1)
        self.assertEqual([e["data"]["phase"] for e in self.events("transfer")], ["started"])
        self.assertEqual(self.host_notices(), [])
        self.transfer.recover()  # the host's next start finishes it, and says so once
        self.assertEqual([e["data"]["phase"] for e in self.events("transfer")], ["started", "done"])
        self.assertEqual((self.host_notices(), self.transfer.unfinished()), (["Moved to Plan B"], []))

    def test_a_move_looks_for_a_program_only_where_one_can_run(self):   # E15 (Task 14 review M5)
        # Hundreds of conversations rest on the mini, listed by an earlier Relay: none has a window or a pid.
        now = time.time()
        for n in range(40):
            self.db.upsert("sessions", {"id": f"rest-{n}", "plan": "a", "cwd": str(self.project), "state": "parked",
                                        "created": now - 86400, "updated": now - 86400, "remote": "window"})
        # One rests by its row while its program still runs in its window.
        live = host_fakes.chat_window(self.sessions, self.project)
        self.wait(lambda: self.state(live) == "idle", "the chat window never started")
        set_state(self.db, live, "parked")
        running = self.sessions.running
        with mock.patch.object(self.sessions, "running", side_effect=running) as checked:
            started = self.transfer.begin("b")
        self.assertEqual([call.args[0]["id"] for call in checked.call_args_list], [live])
        self.assertEqual([e["id"] for e in self.db.get("transfers", started["id"])["data"]["sessions"]], [live])
        self.transfer.finish(started["id"])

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
        real_resume = self.sessions.resume_remote

        def crash_after_starting(sid, plan):
            real_resume(sid, plan)
            raise KeyboardInterrupt("host killed")
        with mock.patch.object(self.sessions, "resume_remote", side_effect=crash_after_starting):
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
                self.assertEqual([c["argv"][0] for c in self.launches(sid, 2)], ["--resume", "--resume"])
                self.assertEqual(self.db.get("sessions", sid)["plan"], "b")
        continues = [p for p in self.db.rows("prompts") if p["text"] == CONTINUE]
        self.assertEqual([p["session"] for p in continues], [busy])
        self.assertEqual(len(self.events("session.moved")), 2)

    def test_a_limit_marks_the_plan_and_moves_nothing(self):
        # The whole host, as the daemon runs it: you move sessions yourself, never Relay.
        app = HostApp(self.cfg)
        sid = host_fakes.chat_window(app.sessions, self.project)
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

    def test_a_move_restarts_the_servers_and_carries_every_open_chat(self):
        folder = self.serve()
        now = time.time()
        self.adopt("old", folder, now - 4 * 86400)  # quiet for longer than a chat window stays open
        self.adopt("quiet", folder, now - 2 * 86400)
        self.adopt("recent", folder, now - 3600)
        result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"]), ("done", ["quiet", "recent"]))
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
        # So does the one quiet for two days: a chat window stays open for three.
        (quiet,) = self.launches("quiet", 1)
        self.assertEqual(quiet["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
        # The one from four days ago ended with its server and stays on disk, where Resume can bring it back.
        self.assertFalse([c for c in host_fakes.calls(self.cfg, "session") if "old" in c["argv"]])
        old = self.db.get("sessions", "old")
        self.assertEqual((old["state"], old["remote"], old["plan"]), ("parked", "server", "a"))
        moved = [(e["session"], e["data"]) for e in self.events("session.moved")]
        self.assertEqual(moved, [(sid, {"from": "a", "to": "b", "reason": "transfer"}) for sid in ("quiet", "recent")])
        self.sessions.resume("old")  # python3 -m Host resume
        (again,) = self.launches("old", 1)
        self.assertEqual((again["argv"][:3], again["env"]["CLAUDE_CONFIG_DIR"]),
                         (["--resume", "old", "--remote-control"], str(self.cfg.plan_dir("b"))))

    def test_a_chat_whose_transcript_has_gone_isnt_moved_as_an_empty_one(self):   # final review, minor
        # Started with --session-id instead, it would be an empty conversation in bypass, reported as moved.
        folder = self.serve()
        for sid in ("kept", "lost"):
            self.adopt(sid, folder, time.time() - 60)
        os.unlink(self.transcript("lost"))
        result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"], result["failed"]), ("failed", ["kept"], ["lost"]))
        self.launches("kept", 1)
        time.sleep(0.5)  # a chat started all the same would have logged its launch by now
        self.assertEqual(self.launches("lost"), [])
        self.assertEqual(self.host_notices()[-1], "Moved to Plan B · relay couldn't move: Relay can't find this "
                                                  "conversation's transcript, so it couldn't bring it back.")

    def test_a_chat_whose_transcript_has_gone_isnt_restarted_as_an_empty_one(self):   # final review, minor
        own = host_fakes.chat_window(self.sessions, self.project)
        self.wait(lambda: self.state(own) == "idle", "the chat window never started")
        os.unlink(self.db.get("sessions", own)["transcript"])
        result = self.transfer.relaunch()
        self.assertEqual((result["phase"], result["failed"]), ("failed", [own]))
        time.sleep(0.5)  # a chat started all the same would have logged its launch by now
        self.assertEqual(len(self.launches(own)), 1)
        self.assertEqual(self.state(own), "parked")  # at rest, where its old program left it
        self.assertEqual(self.host_notices()[-1], "Restarted Claude Code on Plan A. gleam couldn't restart: Relay "
                                                  "can't find this conversation's transcript, so it couldn't bring it "
                                                  "back.")

    def test_a_move_to_a_plan_without_room_stops_nothing(self):   # Review Focus 3
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        sid = host_fakes.chat_window(self.sessions, self.project)
        self.wait(lambda: self.state(sid) == "idle", "the session never started")
        host_fakes.sign_in(self.cfg, "b", loggedIn=False)
        self.plans.refresh()
        with self.assertRaises(HostError) as refused:
            self.transfer.run("b")
        self.assertEqual((str(refused.exception), refused.exception.status), ("Plan B is signed out.", 409))
        host_fakes.sign_in(self.cfg, "b")
        self.plans.refresh()
        self.db.upsert("plans", {"id": "b", "usage": host_fakes.full_until(FUTURE)})
        with self.assertRaises(HostError) as refused:
            self.transfer.run("b")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         (f"Plan B has no room until {clock(FUTURE)}.", 409))
        self.assertEqual(host_fakes.calls(self.cfg, "rc-stop"), [])
        self.assertEqual(self.db.rows("transfers"), [])
        self.assertEqual((self.plans.current(), self.state(sid), self.state("recent")), ("a", "idle", "idle"))
        self.assertTrue(self.tmux.alive(sid))
        self.assertEqual(len(self.launches(sid)), 1)

    def test_a_status_line_at_100_percent_alone_never_keeps_a_move_away_nor_names_a_reset(self):   # Ruling 38
        # The old app's record of one account: its status line read the week at 100% four minutes after the /usage
        # screen read it at 62%, and the account wasn't full.
        now = time.time()
        week = now + 3 * 86400
        screen = {"fiveHour": None, "sevenDay": {"usedPercentage": 62.0, "resetsAt": week}, "observedAt": now - 240}
        UsageProbe(self.db, self.cfg, self.tmux, self.plans)._store("b", screen, now - 240)
        limits = {"seven_day": {"used_percentage": 100, "resets_at": week}}
        line = {"t": now, "event": "statusline", "relay": None, "config": str(self.cfg.plan_dir("b")),
                "data": {"session_id": "chat-b", "rate_limits": limits}}
        with open(self.cfg.spool / "chat-b.jsonl", "a") as stream:
            stream.write(json.dumps(line) + "\n")
        self.ingest.poll()
        self.assertEqual(self.plans.get("b")["usage"]["sevenDay"]["usedPercentage"], 100.0)  # as the panel shows it
        self.assertEqual(self.transfer.run("b")["phase"], "done")
        self.assertEqual(self.plans.current(), "b")
        # Moving away from it names no reset either, as it wasn't full.
        self.assertEqual(self.transfer.run("a")["phase"], "done")
        notice = [e["data"] for e in self.events("notice") if e["session"] is None][-1]
        self.assertEqual(notice, {"text": "Moved to Plan A", "level": "info"})

    def test_a_move_to_a_plan_whose_sign_in_expired_stops_nothing(self):   # Ruling 16
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        lapsed = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 3600))
        host_fakes.sign_in(self.cfg, "b", loginExpiresAt=lapsed)  # Claude Code may still say it's logged in
        self.plans.refresh()
        self.assertEqual(self.plans.status(self.plans.get("b")), "ok")
        with self.assertRaises(HostError) as refused:
            self.transfer.run("b")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         ("Plan B's sign-in expired. Sign in again first.", 409))
        self.assertEqual(host_fakes.calls(self.cfg, "rc-stop"), [])
        self.assertEqual(self.db.rows("transfers"), [])
        self.assertEqual((self.plans.current(), self.state("recent")), ("a", "idle"))
        # A plan cooling after a move to it failed still takes one (Ruling 11): that's Charles's call.
        self.plans.cool("c")
        self.assertEqual(self.plans.status(self.plans.get("c")), "cooling")
        self.assertEqual(self.transfer.run("c")["phase"], "done")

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

    def transcript(self, sid):
        return self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"

    def prompts(self):
        return [(c["env"]["RELAY_SESSION"], c["text"]) for c in host_fakes.calls(self.cfg, "prompt")]

    def test_a_move_never_carries_a_chat_its_server_just_ended_for_claudes_apps(self):   # G fix round, review I1
        # Charles archives a chat on his phone, then moves everything at once: its server ended it a moment ago and
        # serves on. Before the journal is written, it rests as it would once its wait was over: never carried, its
        # turn never carried on, and nothing said, as Charles did it himself.
        folder = self.serve("gleam")
        self.adopt("archived", folder, time.time(), ("UserPromptSubmit", {"prompt": "Clean up archived"}))
        spool_chat_hook(self.cfg, "archived", "SessionEnd", reason="other")
        self.pump()
        self.assertIsNotNone(self.db.get("sessions", "archived")["ended"])  # its server might have been stopping
        for move in (lambda: self.transfer.run("b"), lambda: self.transfer.relaunch(reason="settings")):
            self.assertEqual(move()["moved"], [])
        self.assertEqual((self.launches("archived"), self.state("archived")), ([], "stopped"))
        self.assertEqual([p for p in self.db.rows("prompts") if p["text"] == CONTINUE], [])
        self.assertEqual(self.host_notices(), ["Moved to Plan B", "Restarted Claude Code on Plan B for a settings change."])
        self.assertGreaterEqual(host_sessions.ENDED_WAIT, servers.STOP_GRACE + servers.END_WAIT)  # review Minor 1

    def test_a_move_leaves_the_chats_of_a_server_another_thread_is_stopping_to_that_stop(self):   # G re-review, Minor
        # Another thread is stopping or starting a server, as a folder's removal or the daemon's check of a server that
        # died does. A server that stops ends its chats first, and runs a moment more, so its chats look ended in
        # Claude's apps. Where they go is that stop's to say: a move beginning meanwhile leaves them as they are and
        # journals them, as the daemon's own look leaves them (HostApp.rest_ended).
        folder = self.serve("gleam")
        self.adopt("cut", folder, time.time(), ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        spool_chat_hook(self.cfg, "cut", "SessionEnd", reason="other")
        self.pump()
        self.assertIsNotNone(self.db.get("sessions", "cut")["ended"])
        holding, done = threading.Event(), threading.Event()

        def stopping():  # holds the servers' lock, as Servers.stop does while it waits for a server to end
            with self.servers.lock:
                holding.set()
                done.wait(15)
        holder = threading.Thread(target=stopping)
        holder.start()
        self.assertTrue(holding.wait(5))
        try:
            started = self.transfer.begin("b")
        finally:
            done.set()
            holder.join()
        self.assertEqual(self.state("cut"), "running")  # not rested as ended in Claude's apps
        journal = self.db.get("transfers", started["id"])
        self.assertEqual([entry["id"] for entry in journal["data"]["sessions"]], ["cut"])
        self.transfer.finish(started["id"])

    def test_a_move_logs_what_it_told_charles_of_a_held_turn_claude_hadnt_begun_to_answer(self):   # review Minor 8
        # An approval an earlier Relay held, before Claude's first block: Charles is told Claude hadn't begun to
        # answer, and the log says the same.
        folder = self.serve("gleam")
        self.adopt("held", folder, time.time(), ("UserPromptSubmit", {"prompt": "Push the fix"}), replied=False)
        set_state(self.db, "held", "needs_you")
        with self.assertLogs("relay.host", "INFO") as logged:
            self.transfer.run("b")
        said = "\n".join(logged.output)
        self.assertIn("held's cut-off turn doesn't carry on after the move: Claude hadn't begun to answer, so Charles "
                      "is told", said)
        self.assertNotIn("waiting for Charles", said)

    def test_a_move_asks_claude_to_restart_the_background_work_it_stopped(self):   # G5, 2026-12-09
        # A chat's turn had ended while its agents ran. The move stopped them, nothing was sent, and the chat sat
        # there idle. Relay now asks each such chat to restart what's still needed, and leaves the rest alone.
        folder = self.serve("gleam")
        for sid, prompt in (("building", "Fix the build"), ("serving", "Run the dev server"), ("done", "Lint it")):
            self.adopt(sid, folder, time.time() - 60, ("UserPromptSubmit", {"prompt": prompt}))
            host_fakes.finish_turn(self.transcript(sid), "Started it")
            spool_chat_hook(self.cfg, sid, "Stop")
            host_fakes.run_in_background(self.transcript(sid), f"b-{sid}")
        host_fakes.background_done(self.transcript("done"), "b-done")
        self.pump()
        self.assertEqual(sorted(self.transfer.run("b")["moved"]), ["building", "done", "serving"])
        asked = [("building", CONTINUE_BACKGROUND), ("serving", CONTINUE_BACKGROUND)]
        self.wait(lambda: sorted(self.prompts()) == asked, "the stopped work was never asked for again")
        said = [e["data"] for e in self.events("notice") if e["session"] is None]
        self.assertEqual(said, [{"level": "info", "text": (
            "Moved to Plan B · asking gleam: Fix the build and gleam: Run the dev server to restart the background "
            "work the move stopped")}])
        for _ in range(10):  # once each
            self.pump()
            time.sleep(0.05)
        self.assertEqual(sorted(self.prompts()), asked)

    def test_a_move_only_names_background_work_it_may_not_ask_to_restart(self):   # 2026-12-09
        # Relay sends nothing to a chat Charles stopped, to one waiting for his answer, or to one an error other than
        # a usage limit ended: the notice names their stopped work. One cut off mid-turn carries on, and is told what
        # stopped with it.
        folder = self.serve("gleam")
        chats = (("busy", "Cut the reel", ()), ("stopped", "Delete the old migrations", ()),
                 ("asking", "Pick a name", ()), ("failed", "Ship it", (("StopFailure", {"error": "server_error"}),)))
        for sid, prompt, after in chats:
            self.adopt(sid, folder, time.time() - 60, ("UserPromptSubmit", {"prompt": prompt}), *after)
            host_fakes.run_in_background(self.transcript(sid), f"a-{sid}", agent=True)
        host_fakes.stop_turn(self.transcript("stopped"), "Delete the old migrations")
        host_fakes.call_tool(self.transcript("asking"), "AskUserQuestion")
        host_fakes.fail_turn(self.transcript("failed"), "server_error", "API Error: Connection dropped")
        self.assertEqual(sorted(self.transfer.run("b")["moved"]), ["asking", "busy", "failed", "stopped"])
        self.wait(lambda: self.prompts() == [("busy", CONTINUE_BACKGROUND)], "the cut-off turn never carried on")
        self.wait(lambda: {self.state(sid) for sid, _, _ in chats[1:]} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("busy", CONTINUE_BACKGROUND)])
        notices = [e["data"] for e in self.events("notice") if e["session"] is None]
        self.assertEqual(notices[1:], [{"level": "warn", "text": (
            "Moved to Plan B and stopped background work in gleam: Delete the old migrations, gleam: Pick a name and "
            "gleam: Ship it · asking gleam: Cut the reel to restart the background work the move stopped")}])
        self.assertIn("gleam: Pick a name while Claude was waiting for you", notices[0]["text"])

    def test_a_chat_that_waits_or_failed_with_work_running_is_sent_nothing(self):   # 2026-12-09 review
        # No hook says a turn that a background notice began, so a chat can be waiting for Charles, or have ended in an
        # error, while its hooks say idle: its work is named, never asked for.
        folder = self.serve("gleam")
        for sid, prompt in (("asking", "Pick a name"), ("failed", "Ship it")):
            self.adopt(sid, folder, time.time() - 60, ("UserPromptSubmit", {"prompt": prompt}))
            host_fakes.finish_turn(self.transcript(sid), "Started both")
            spool_chat_hook(self.cfg, sid, "Stop")
            host_fakes.run_in_background(self.transcript(sid), f"a-{sid}", agent=True)
            host_fakes.run_in_background(self.transcript(sid), f"b-{sid}")
            host_fakes.background_done(self.transcript(sid), f"b-{sid}", how="turn")
        host_fakes.call_tool(self.transcript("asking"), "AskUserQuestion")
        host_fakes.fail_turn(self.transcript("failed"), "server_error", "API Error: Connection dropped")
        self.pump()
        self.assertEqual({self.state(sid) for sid in ("asking", "failed")}, {"idle"})
        self.assertEqual(sorted(self.transfer.run("b")["moved"]), ["asking", "failed"])
        self.wait(lambda: {self.state(sid) for sid in ("asking", "failed")} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts(), self.db.rows("prompts")), ([], []))
        self.assertEqual(self.host_notices(), [
            "Relay moved gleam: Pick a name while Claude was waiting for you, so it didn't carry on. Reply to Claude "
            "there if you still want it to go on.",
            "Moved to Plan B and stopped background work in gleam: Pick a name and gleam: Ship it"])

    def test_a_chat_stopped_before_it_could_be_asked_says_its_work_wasnt_restarted(self):   # 2026-12-09
        self.sessions.settle = 30.0  # nothing is pasted into a window this new
        folder = self.serve("gleam")
        self.adopt("building", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the build"}))
        host_fakes.finish_turn(self.transcript("building"), "Started it")
        spool_chat_hook(self.cfg, "building", "Stop")
        host_fakes.run_in_background(self.transcript("building"), "b-building")
        self.pump()
        self.assertEqual(self.transfer.run("b")["moved"], ["building"])
        self.wait(lambda: self.state("building") == "idle", "the moved chat never started")
        self.assertTrue(self.sessions.stop("building"))
        self.assertEqual(self.host_notices()[-1], (
            "The move stopped background work in gleam: Fix the build, and Relay couldn't ask Claude to restart it: "
            "Relay stopped it first. Ask Claude there to start it again if you still want it."))

    def test_a_moves_journal_counts_agents_started_before_the_transcripts_last_4_mb(self):   # restart-background
        # Each chat's journal entry says whether a stop cut background work, read before its program stops: a
        # server's chat's before the servers stop, a chat window's before it's told to. Both count agents however far
        # back in a long transcript they started.
        folder = self.serve("gleam")
        self.adopt("reels", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Plan the reels"}))
        host_fakes.finish_turn(self.transcript("reels"), "Started the agents")
        spool_chat_hook(self.cfg, "reels", "Stop")
        self.adopt("windowed", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Check the cuts"}))
        host_fakes.finish_turn(self.transcript("windowed"), "Started an agent")
        spool_chat_hook(self.cfg, "windowed", "Stop")
        self.pump()
        set_state(self.db, "windowed", "parked")  # its server ended it, and it's back in a window of its own
        self.sessions.resume("windowed")
        self.wait(lambda: self.state("windowed") == "idle", "windowed's window never started")
        for sid in ("reels", "windowed"):
            host_fakes.run_in_background(self.transcript(sid), f"a-{sid}", agent=True)
            host_fakes.ordinary_turns(self.transcript(sid), transcripts.TRANSCRIPT_TAIL + 64 * 1024)
        result = self.transfer.run("b")
        self.assertEqual(sorted(result["moved"]), ["reels", "windowed"])
        journal = self.db.get("transfers", result["id"])["data"]
        self.assertEqual({entry["id"]: entry.get("background") for entry in journal["sessions"]},
                         {"reels": True, "windowed": True})
        (notice,) = self.host_notices()
        self.assertTrue(notice.startswith("Moved to Plan B · asking "), notice)
        self.assertIn("gleam: Plan the reels", notice)
        self.assertIn("gleam: Check the cuts", notice)

    def test_a_turn_stopped_in_claudes_apps_is_not_continued_after_a_move(self):
        folder = self.serve()
        asked = {"stopped": "Delete the old migrations", "stopped-in-a-tool": "Rename the lesson files",
                 "busy": "Fix the coupon bug"}
        for sid, prompt in asked.items():
            self.adopt(sid, folder, time.time() - 600, ("UserPromptSubmit", {"prompt": prompt}))
        # Charles stops two of the turns from his phone. Claude Code runs no hook for that, so their hooks still say
        # running; it marks each transcript instead.
        host_fakes.stop_turn(self.transcript("stopped"), asked["stopped"])
        host_fakes.stop_turn(self.transcript("stopped-in-a-tool"), asked["stopped-in-a-tool"], tool_use=True)
        self.assertEqual({self.state(sid) for sid in asked}, {"running"})
        result = self.transfer.run("b")
        self.assertEqual(sorted(result["moved"]), sorted(asked))
        # Only the turn still under way when the move cut it carries on.
        self.wait(lambda: self.prompts() == [("busy", CONTINUE)], "the continue message never arrived")
        self.wait(lambda: {self.state(sid) for sid in asked} == {"idle"}, "the moved chats never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("busy", CONTINUE)])
        self.assertEqual([p["session"] for p in self.db.rows("prompts")], ["busy"])
        journal = self.db.get("transfers", result["id"])
        self.assertEqual({e["id"]: e["midTurn"] for e in journal["data"]["sessions"]},
                         {"busy": True, "stopped": False, "stopped-in-a-tool": False})

    def test_a_turn_stopped_after_the_journal_was_written_is_not_continued(self):
        folder = self.serve()
        self.adopt("busy", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        tid = self.transfer.begin("b")["id"]  # a host that dies here finishes the journal when it starts again
        host_fakes.stop_turn(self.transcript("busy"), "Fix the coupon bug")  # meanwhile, Charles stops the turn
        self.assertEqual(self.transfer.finish(tid)["moved"], ["busy"])
        self.wait(lambda: self.state("busy") == "idle", "the moved chat never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts(), self.db.rows("prompts")), ([], []))
        self.transfer.recover()  # and finishing it again changes nothing
        self.assertEqual(self.db.rows("prompts"), [])

    def window_mid_turn(self, sid, folder, prompt):
        """A chat in a window of Relay's own, its turn under way."""
        self.adopt(sid, folder, time.time() - 60)
        set_state(self.db, sid, "parked")  # its server ended it
        self.sessions.resume(sid)
        self.wait(lambda: self.state(sid) == "idle", f"{sid}'s window never started")
        self.tmux.paste(sid, prompt)  # from Charles's phone
        self.tmux.enter(sid)
        self.wait(lambda: self.state(sid) == "running", f"{sid}'s turn never started")

    def test_a_mark_made_by_relays_own_stop_or_after_it_never_keeps_a_turn_from_carrying_on(self):
        folder = self.serve()
        # Should a program told to stop mark its turn stopped, and a resumed one note a tool call it was cut in, as
        # Claude Code might: neither is Charles stopping it.
        host_fakes.set_mode(self.cfg, hold_turn=True, mark_on_term=True, mark_on_resume=True)
        self.window_mid_turn("windowed", folder, "Fix the coupon bug")
        self.adopt("served", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Run the migration"}))
        stop_all = self.servers.stop_all

        def stop_all_marking():  # the server's program for its chat marks the turn as it stops
            stuck = stop_all()
            host_fakes.stop_turn(self.transcript("served"), "Run the migration")
            return stuck
        with mock.patch.object(self.servers, "stop_all", side_effect=stop_all_marking):
            result = self.transfer.run("b")
        self.assertEqual(sorted(result["moved"]), ["served", "windowed"])
        expected = sorted([("windowed", "Fix the coupon bug"), ("windowed", CONTINUE), ("served", CONTINUE)])
        self.wait(lambda: sorted(self.prompts()) == expected, "the cut-off turns never carried on")
        # The moments a mark has to predate are in the journal, so finishing it again judges the same way.
        journal = self.db.get("transfers", result["id"])["data"]
        (windowed,) = [e for e in journal["sessions"] if e["id"] == "windowed"]
        self.assertLessEqual(journal["stoppingAt"], windowed["stoppingAt"])

    def host_notices(self):
        return [e["data"]["text"] for e in self.events("notice") if e["session"] is None]

    def test_a_window_carries_on_only_a_turn_its_screen_showed_running(self):   # Ruling 21
        folder = self.serve("gleam")
        host_fakes.set_mode(self.cfg, first_think=True)  # Claude hasn't begun to answer: nothing is recorded yet
        self.window_mid_turn("thinking", folder, "Count to three thousand")
        self.window_mid_turn("unanswered", folder, "Fix the login screen")
        # Charles stops one before Claude's first reply: Claude Code marks nothing, runs no hook, and puts the prompt
        # back in the box, so its hooks still say running.
        self.tmux.send_keys("unanswered", "Escape")
        host_fakes.wait_until(lambda: "❯ Fix the login screen" in self.tmux.capture("unanswered", lines=0))
        self.pump()
        self.assertEqual((self.state("thinking"), self.state("unanswered")), ("running", "running"))
        self.assertFalse(turn_stopped(self.transcript("unanswered")))
        host_fakes.set_mode(self.cfg)
        result = self.transfer.run("b")
        self.assertEqual(sorted(result["moved"]), ["thinking", "unanswered"])
        # The turn its screen showed running carries on; the other is never sent again.
        self.wait(lambda: self.prompts()[-1:] == [("thinking", CONTINUE)], "the running turn never carried on")
        self.wait(lambda: self.state("unanswered") == "idle", "the moved chat never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(sorted(self.prompts()), sorted([("thinking", "Count to three thousand"),
                                                         ("unanswered", "Fix the login screen"),
                                                         ("thinking", CONTINUE)]))
        self.assertIn("Relay moved gleam: Fix the login screen before Claude answered its last prompt, so it didn't "
                      "send it on. Send it again if you still want it.", self.host_notices())
        # What its screen showed just before Relay stopped it is in the journal, so finishing it again decides the
        # same way (test_a_move_cut_short_after_a_windows_stop_judges_it_by_its_screen_before_the_stop).
        journal = self.db.get("transfers", result["id"])["data"]
        shown = {e["id"]: (e["underWay"], e["replied"]) for e in journal["sessions"]}
        self.assertEqual(shown, {"thinking": (True, False), "unanswered": (False, False)})

    def test_only_a_usage_limit_carries_a_failed_turn_on_after_a_move(self):   # Ruling 28
        folder = self.serve("gleam")
        failed = (("limited", "Run the migration", False, "rate_limit",
                   "You've hit your weekly limit · resets Nov 6 at 5am"),
                  ("dropped", "Fix the coupon bug", True, "server_error", "API Error: Connection dropped (ECONNRESET)"),
                  ("blocked", "Fix the login screen", False, "invalid_request",
                   "API Error: Request blocked before it reached the API"))
        for sid, prompt, replied, kind, text in failed:  # each turn ended in an API error, its hook said so
            self.adopt(sid, folder, time.time() - 60, ("UserPromptSubmit", {"prompt": prompt}),
                       ("StopFailure", {"error": kind}), replied=replied)
            host_fakes.fail_turn(self.transcript(sid), kind, text)
        # And one in a window of Relay's own, idle on its screen once its API failed partway through a reply.
        self.adopt("windowed", folder, time.time() - 60)
        set_state(self.db, "windowed", "parked")  # its server ended it
        self.sessions.resume("windowed")
        self.wait(lambda: self.state("windowed") == "idle", "the chat window never started")
        transcript = Path(self.db.get("sessions", "windowed")["transcript"])
        host_fakes.begin_turn(transcript, "Rename the lesson files")
        host_fakes.fail_turn(transcript, "server_error", "API Error: Can't reach the API server")
        host_fakes.spool_hook(self.cfg, "windowed", "StopFailure", error="server_error")
        self.ingest.poll()
        self.assertEqual({self.state(sid) for sid in ("limited", "dropped", "blocked", "windowed")}, {"error"})
        self.assertEqual(sorted(self.transfer.run("b")["moved"]), ["blocked", "dropped", "limited", "windowed"])
        # Only the turn a usage limit stopped carries on, on the plan with room. The others had ended, as Claude's
        # apps showed: nothing was cut, so nothing is sent and nothing more is said.
        self.wait(lambda: self.prompts() == [("limited", CONTINUE)], "the limited turn never carried on")
        self.wait(lambda: {self.state(sid) for sid in ("dropped", "blocked", "windowed")} == {"idle"},
                  "the moved chats never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("limited", CONTINUE)])
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def test_a_servers_chat_carries_on_only_once_claude_had_begun_to_answer(self):   # Ruling 21
        folder = self.serve("gleam")
        for sid, prompt, replied in (("answering", "Run the migration", True),
                                     ("asked", "Fix the login screen", False)):
            self.adopt(sid, folder, time.time() - 60, ("UserPromptSubmit", {"prompt": prompt}), replied=replied)
        self.assertEqual((self.state("answering"), self.state("asked")), ("running", "running"))
        result = self.transfer.relaunch()
        self.assertEqual(sorted(result["moved"]), ["answering", "asked"])
        self.wait(lambda: self.prompts() == [("answering", CONTINUE)], "the answered turn never carried on")
        self.wait(lambda: self.state("asked") == "idle", "the chat never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("answering", CONTINUE)])
        self.assertIn("Relay restarted gleam: Fix the login screen before Claude answered its last prompt, so it "
                      "didn't send it on. Send it again if you still want it.", self.host_notices())

    def test_a_move_finishes_though_a_sessions_row_goes_before_it_says_so(self):
        folder = self.serve("gleam")
        self.adopt("asked", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the login screen"}),
                   replied=False)
        resume = self.sessions.resume_remote

        def resume_then_lose_the_row(sid, plan_id):
            resume(sid, plan_id)
            self.db.delete("sessions", sid)
        with mock.patch.object(self.sessions, "resume_remote", side_effect=resume_then_lose_the_row):
            result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"]), ("done", ["asked"]))
        self.assertIn("Relay moved asked before Claude answered its last prompt, so it didn't send it on. Send it "
                      "again if you still want it.", self.host_notices())

    def test_a_turn_that_ended_before_relay_stopped_its_program_doesnt_carry_on(self):   # Ruling 21
        folder = self.serve("gleam")
        self.adopt("done", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Run the migration"}))
        tid = self.transfer.begin("b")["id"]  # a host that dies here finishes the journal when it starts again
        spool_chat_hook(self.cfg, "done", "Stop", last_assistant_message="Migrated.")  # meanwhile the turn ends
        self.ingest.poll()
        self.assertEqual(self.transfer.finish(tid)["moved"], ["done"])
        self.wait(lambda: self.state("done") == "idle", "the moved chat never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts(), self.db.rows("prompts")), ([], []))
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def test_a_turn_claude_code_recorded_as_finished_doesnt_carry_on(self):   # E2 (hunt 2B I1, probe_finished)
        folder = self.serve("gleam")
        self.adopt("done", folder, time.time() - 120, ("UserPromptSubmit", {"prompt": "Rename the lesson files"}))
        # Claude finishes the turn, and Claude Code records it ending, but its Stop hook's line never reaches the
        # spool (a full disk: hook.py logs and exits 0). By its hooks it still runs.
        host_fakes.finish_turn(self.transcript("done"), "Renamed all 12 lesson files.")
        spool = self.cfg.spool / "done.jsonl"
        os.chmod(spool, 0o400)  # stands in for ENOSPC: the append fails with an OSError
        try:
            code = hook.main(["hook", "--root", str(self.cfg.host)],
                             stdin=io.StringIO(json.dumps({"session_id": "done", "hook_event_name": "Stop",
                                                           "last_assistant_message": "Renamed all 12 lesson files."})),
                             stdout=io.StringIO(), environ={"CLAUDE_CONFIG_DIR": str(self.cfg.plan_dir("a"))})
        finally:
            os.chmod(spool, 0o600)
        self.ingest.poll()
        self.assertEqual((code, self.state("done")), (0, "running"))
        self.assertEqual(self.transfer.run("b")["moved"], ["done"])
        self.wait(lambda: self.state("done") == "idle", "the moved chat never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts(), self.db.rows("prompts")), ([], []))
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def test_a_turn_that_finishes_as_relay_stops_it_doesnt_carry_on(self):   # fix wave E review, minor 4
        # SIGTERM writes nothing to a transcript (2.1.332), so what Claude Code records of a turn ending once Relay
        # began stopping it is the turn's own: it finished in the moment before its program was told to end, or as
        # its server let it finish.
        folder = self.serve("gleam")
        host_fakes.set_mode(self.cfg, hold_turn=True)
        self.window_mid_turn("windowed", folder, "Rename the lesson files")
        self.adopt("served", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Run the migration"}))
        stop, stop_all = self.sessions.stop, self.servers.stop_all

        def stop_finishing(sid, **kwargs):  # the turn ends between the screen's read and the SIGTERM
            time.sleep(0.01)  # a moment after Relay began stopping it: Claude Code's times are to the millisecond
            host_fakes.finish_turn(self.transcript(sid), "Renamed all 12 lesson files.")
            return stop(sid, **kwargs)

        def stop_all_finishing():  # the server's chat finishes its turn as its server stops
            stuck = stop_all()
            host_fakes.finish_turn(self.transcript("served"), "Ran it.")
            return stuck
        with mock.patch.object(self.sessions, "stop", side_effect=stop_finishing), \
                mock.patch.object(self.servers, "stop_all", side_effect=stop_all_finishing):
            self.assertEqual(sorted(self.transfer.run("b")["moved"]), ["served", "windowed"])
        self.wait(lambda: {self.state(sid) for sid in ("windowed", "served")} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("windowed", "Rename the lesson files")])
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def test_a_window_idle_on_its_screen_before_the_stop_carries_nothing_on(self):   # E2 (hunt 2B I1)
        folder = self.serve("gleam")
        self.window_mid_turn("answered", folder, "Rename the lesson files")
        self.wait(lambda: self.state("answered") == "idle", "the turn never ended")
        # Claude answered a prompt from Charles's phone, but neither its Stop hook nor its records of the turn ending
        # reached Relay: its transcript ends with the reply, and its hooks say it runs. Its screen shows Claude idle
        # at its prompt.
        host_fakes.begin_turn(self.transcript("answered"), "Now the signup screen", replied=False)
        host_fakes.finish_turn(self.transcript("answered"), "Fixed the signup screen.", ended=False)
        set_state(self.db, "answered", "running")
        self.assertEqual(self.transfer.run("b")["moved"], ["answered"])
        self.wait(lambda: self.state("answered") == "idle", "the moved chat never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("answered", "Rename the lesson files")])
        self.assertEqual([p for p in self.db.rows("prompts") if p["text"] == CONTINUE], [])
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])
        (entry,) = self.db.get("transfers", self.db.rows("transfers")[0]["id"])["data"]["sessions"]
        self.assertEqual((entry["midTurn"], entry["underWay"], entry["idle"], entry["replied"]),
                         (True, False, True, True))

    def test_a_chat_moved_to_a_plan_that_never_had_remote_control_turns_it_on(self):   # E3 (hunt 2B I4)
        folder = self.serve("gleam")  # plan a: its server's question was answered, as Relay's servers answer it
        self.adopt("busy", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        self.assertFalse((self.cfg.plan_dir("b") / "rc-enabled").exists())  # plan b has never had Remote Control
        host_fakes.set_mode(self.cfg, chat_asks_enable=True)
        self.assertEqual(self.transfer.run("b")["moved"], ["busy"])
        # After the move, the daemon's loop: plan b's server and the moved chat each ask once, and Relay answers each.
        daemon_loop = lambda: (self.servers.check(), self.sessions.watch_remote())
        self.wait(lambda: (daemon_loop(), self.prompts())[1] == [("busy", CONTINUE)],
                  "the cut-off turn never carried on", timeout=20)
        self.assertEqual([c["answer"] for c in host_fakes.calls(self.cfg, "enable-answered")], ["y"])
        for _ in range(10):  # and nothing more is typed in it
            daemon_loop()
            self.pump()
            time.sleep(0.05)
        self.assertEqual([c["answer"] for c in host_fakes.calls(self.cfg, "enable-answered")], ["y"])
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    # Server chats whose turns were cut while Claude had begun to answer: two wait for Charles, on his answer to a
    # question or his approval of a plan, and the rest ran in another mode than bypass, the one Relay starts every chat
    # in, but for the last: one went into plan mode, and others ran as Claude's apps can start a chat, in plan mode,
    # accepting edits, in Auto and in Manual.
    WAITING = {"asking": ("AskUserQuestion", None), "approving": ("ExitPlanMode", None)}
    CARRIED = {"planning": ("EnterPlanMode", None), "plan": (None, "plan"), "accepting": (None, "acceptEdits"),
               "auto": (None, "auto"), "manual": (None, "manual"), "busy": (None, None)}

    def held_turns(self, folder):
        for sid, (tool, mode) in {**self.WAITING, **self.CARRIED}.items():
            data = {"prompt": f"Clean up {sid}", "permission_mode": mode or "bypassPermissions"}
            self.adopt(sid, folder, time.time() - 60, ("UserPromptSubmit", data))
            if tool:
                host_fakes.call_tool(self.transcript(sid), tool)

    def assertHeldBack(self, done, verb):
        """Each turn carries on, whatever mode it ran in, but one that waited for Charles (Ruling 36)."""
        carried = sorted((sid, CONTINUE) for sid in self.CARRIED)
        self.wait(lambda: sorted(self.prompts()) == carried, "a cut-off turn never carried on")
        self.wait(lambda: {self.state(sid) for sid in self.WAITING} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(sorted(self.prompts()), carried)
        waited = ("while Claude was waiting for you, so it didn't carry on. Reply to Claude there if you still want it "
                  "to go on.")
        self.assertEqual(sorted(self.host_notices()), sorted([
            f"Relay {verb} gleam: Clean up asking {waited}", f"Relay {verb} gleam: Clean up approving {waited}",
            done]))

    def test_a_move_carries_on_a_turn_whatever_mode_it_ran_in_unless_it_waited_for_charles(self):   # Ruling 36
        self.held_turns(self.serve("gleam"))
        self.assertEqual(len(self.transfer.run("b")["moved"]), 8)
        self.assertHeldBack("Moved to Plan B", "moved")

    def test_a_relaunch_carries_on_a_turn_whatever_mode_it_ran_in_unless_it_waited_for_charles(self):   # Ruling 36
        self.held_turns(self.serve("gleam"))
        self.assertEqual(len(self.transfer.relaunch(reason="settings")["moved"]), 8)
        self.assertHeldBack("Restarted Claude Code on Plan A for a settings change. gleam: Clean up asking, gleam: "
                            "Clean up approving, gleam: Clean up planning and 5 others continue in new sessions with "
                            "the same names, and Claude shows the old ones as archived.", "restarted")

    def test_a_stop_that_refuses_the_question_a_turn_waits_on_still_keeps_it_from_carrying_on(self):   # E13
        folder = self.serve("gleam")
        # Should a program told to stop refuse the tool call its turn waits in, as Claude Code does one it interrupts,
        # the transcript no longer shows the wait once the program is gone.
        host_fakes.set_mode(self.cfg, hold_turn=True, mark_on_term=True)
        self.window_mid_turn("windowed", folder, "Clean up windowed")
        self.adopt("served", folder, time.time() - 60,
                   ("UserPromptSubmit", {"prompt": "Clean up served", "permission_mode": "bypassPermissions"}))
        host_fakes.call_tool(self.transcript("served"), "ExitPlanMode")
        stop_all = self.servers.stop_all

        def stop_all_refusing():
            host_fakes.call_tool(self.transcript("windowed"), "AskUserQuestion")  # Claude asks as the move begins
            stuck = stop_all()
            host_fakes.refuse_tool(self.transcript("served"), "ExitPlanMode")  # its server's program, as it stops
            return stuck
        with mock.patch.object(self.servers, "stop_all", side_effect=stop_all_refusing):
            self.assertEqual(sorted(self.transfer.run("b")["moved"]), ["served", "windowed"])
        self.wait(lambda: {self.state(sid) for sid in ("windowed", "served")} == {"idle"}, "the chats never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("windowed", "Clean up windowed")])
        waited = ("while Claude was waiting for you, so it didn't carry on. Reply to Claude there if you still want it "
                  "to go on.")
        self.assertEqual(sorted(self.host_notices()), sorted([
            f"Relay moved gleam: Clean up windowed {waited}", f"Relay moved gleam: Clean up served {waited}",
            "Moved to Plan B"]))

    def test_a_chat_window_turn_an_earlier_relay_held_for_an_approval_never_carries_on(self):   # E13, probe_needs_you
        transcript = self.legacy_session("held", active=600)
        HostDB(self.cfg.db_path)  # the upgraded host opens the store
        self.wait(lambda: self.state("held") == "idle", "the session never started")
        # Charles asked from his phone; Claude called Bash; the old hook held it, and Claude Code's dialog waits.
        host_fakes.spool_hook(self.cfg, "held", "UserPromptSubmit", prompt="Push the fix",
                              permission_mode="acceptEdits")
        self.pump()
        host_fakes.begin_turn(transcript, "Push the fix", replied=False)
        host_fakes.call_tool(transcript, "Bash", {"command": "git push --force"})
        set_state(self.db, "held", "needs_you")
        self.assertEqual(self.transfer.relaunch(reason="settings")["moved"], ["held"])
        self.assertEqual(self.launches("held", 2)[-1]["argv"][:4],
                         ["--resume", "held", "--remote-control", "Push the fix"])  # named by its first prompt
        self.wait(lambda: self.state("held") == "idle", "the chat never came back")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts(), [p for p in self.db.rows("prompts") if p["text"] == CONTINUE]), ([], []))
        self.assertEqual(self.host_notices(), [
            "Relay restarted gleam: Push the fix while Claude was waiting for you, so it didn't carry on. Reply to "
            "Claude there if you still want it to go on.", "Restarted Claude Code on Plan A for a settings change."])

    def legacy_session(self, sid, active):
        """A session the chat window started, as an older host left it on the mini: no Remote Control row, its program
        still running in its own permission mode with that host's overlay, whose hooks held approvals for a screen,
        and its last prompt or reply `active` seconds ago. Its transcript."""
        transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.touch()
        now = time.time()
        self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": str(self.project), "state": "starting",
                                    "created": now - 7 * 86400, "updated": now, "transcript": str(transcript),
                                    "permission_mode": "acceptEdits", "last_activity": now - active})
        hook = shlex.join([self.cfg.python, "-I", str(self.cfg.hook_script), "hook", "--root", str(self.cfg.host),
                           "--hold", "1500"])
        settings = self.cfg.host / "overlay.json"
        settings.write_text(json.dumps({"hooks": {event: [{"hooks": [{"type": "command", "command": hook,
                                                                       "timeout": 1800}]}]
                                                  for event in ("SessionStart", "UserPromptSubmit", "PreToolUse",
                                                                "PermissionRequest", "Stop", "SessionEnd")}}))
        argv = claude_command(self.cfg, self.cfg.plan_dir("a"), ["--resume", sid, "--settings", str(settings),
                                                                 "--permission-mode", "acceptEdits"],
                              extra_env={"RELAY_SESSION": sid})
        pid = self.tmux.open(sid, argv, self.project)
        self.db.upsert("sessions", {"id": sid, "pid": pid, "pid_start": processes.started(pid)})
        return transcript

    def test_a_move_takes_the_chat_windows_sessions_as_chat_windows(self):   # C1 (hunt 2B)
        # Two of the sessions the chat window started still run as the host is upgraded. Charles stopped a turn in one
        # from his phone; the other has had nothing from him for four days.
        stopped = self.legacy_session("stopped", active=60)
        self.legacy_session("aged", active=4 * 86400)
        HostDB(self.cfg.db_path)  # the upgraded host opens the store: they're chat windows now
        self.wait(lambda: self.state("stopped") == self.state("aged") == "idle", "the sessions never started")
        host_fakes.spool_hook(self.cfg, "stopped", "UserPromptSubmit", prompt="Delete the old migrations")
        host_fakes.stop_turn(stopped, "Delete the old migrations")  # no hook says so: its transcript has the mark
        self.pump()
        self.assertEqual(self.state("stopped"), "running")
        result = self.transfer.run("b")
        # The one with a prompt a minute ago carries on in Remote Control under plan b, and the turn he stopped
        # stays stopped.
        self.assertEqual(result["moved"], ["stopped"])
        launch = self.launches("stopped", 2)[-1]
        self.assertEqual(launch["argv"], ["--resume", "stopped", "--remote-control", "Delete the old migrations",
                                          "--name", "Delete the old migrations", "--permission-mode",
                                          "bypassPermissions", "--settings", str(self.cfg.rc_settings)])
        self.assertEqual(launch["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
        self.wait(lambda: self.state("stopped") == "idle", "the moved chat never started")
        for _ in range(10):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.db.rows("prompts"), [])
        # The other stays on disk under plan a, at rest, as a chat with nothing in three days does.
        aged = self.db.get("sessions", "aged")
        self.assertEqual((aged["state"], aged["plan"], len(self.launches("aged"))), ("parked", "a", 1))

    def test_a_cut_off_turn_doesnt_carry_on_once_charles_sends_his_own_prompt(self):   # Ruling 19
        folder = self.serve("gleam")
        self.adopt("busy", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        self.sessions.settle = 5.0  # the moved chat has only just gone idle when Charles types in it
        self.assertEqual(self.transfer.run("b")["moved"], ["busy"])
        self.wait(lambda: self.state("busy") == "idle", "the moved chat never started")
        self.assertEqual([p["status"] for p in self.db.rows("prompts")], ["queued"])  # its continue message
        self.tmux.send_keys("busy", "-l", "Never mind, fix the signup screen")  # from his phone
        self.tmux.send_keys("busy", "Enter")
        self.wait(lambda: [p["status"] for p in self.db.rows("prompts")] == ["failed"],
                  "the continue message never failed")
        self.sessions.settle = 0.2
        for _ in range(20):
            self.pump()
            time.sleep(0.05)
        self.assertEqual(self.prompts(), [("busy", "Never mind, fix the signup screen")])

    def test_a_moved_chat_that_ends_before_its_turn_carries_on_is_told(self):   # Ruling 18
        folder = self.serve("gleam")
        self.adopt("busy", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        self.sessions.settle = 30.0  # its window has only just gone idle when its program ends
        self.assertEqual(self.transfer.run("b")["moved"], ["busy"])
        self.wait(lambda: self.state("busy") == "idle", "the moved chat never started")
        pid = self.db.get("sessions", "busy")["pid"]
        os.kill(pid, signal.SIGKILL)
        host_fakes.wait_until(lambda: not alive(pid) and not self.tmux.alive("busy"))
        self.assertEqual(self.sessions.reap(), [])  # it comes back, but its cut-off turn doesn't carry on
        self.assertEqual(len(self.launches("busy", 2)), 2)
        self.wait(lambda: self.state("busy") == "idle", "the chat never came back")
        self.sessions.settle = 0.2
        for _ in range(20):
            self.pump()
            time.sleep(0.05)
        self.assertEqual((self.prompts(), [p["status"] for p in self.db.rows("prompts")]), ([], ["failed"]))
        self.assertEqual(self.host_notices(), [
            "Moved to Plan B",
            "Claude's reply in gleam: Fix the coupon bug was cut off by the move and didn't carry on: Claude Code "
            "ended there before Relay could continue it. Ask Claude to continue if you still want it."])

    def test_a_move_cut_short_after_a_windows_stop_judges_it_by_its_screen_before_the_stop(self):   # Ruling 21
        folder = self.serve("gleam")
        host_fakes.set_mode(self.cfg, first_think=True)  # its screen shows the turn running; nothing is recorded
        self.window_mid_turn("thinking", folder, "Count to three thousand")
        host_fakes.set_mode(self.cfg)
        stop = self.sessions.stop

        def stop_then_die(sid, **kwargs):
            stop(sid, **kwargs)
            raise KeyboardInterrupt("host killed")  # just after Relay stopped its program

        with mock.patch.object(self.sessions, "stop", side_effect=stop_then_die):
            with self.assertRaises(KeyboardInterrupt):
                self.transfer.run("b")
        self.tmux.kill_window("thinking")  # the host comes back with nothing of that screen left to read
        self.transfer.recover()
        self.wait(lambda: self.prompts()[-1:] == [("thinking", CONTINUE)], "the cut-off turn never carried on")
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def test_a_move_cut_short_as_its_servers_stop_still_carries_a_cut_turn_on(self):   # Ruling 21
        folder = self.serve("gleam")
        self.adopt("served", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Run the migration"}))
        stop_all = self.servers.stop_all

        def stop_all_then_die():  # its chat marks its turn and ends as its server stops, and the host dies then
            stop_all()
            host_fakes.stop_turn(self.transcript("served"), "Run the migration")
            spool_chat_hook(self.cfg, "served", "SessionEnd", reason="other")
            raise KeyboardInterrupt("host killed")
        with mock.patch.object(self.servers, "stop_all", side_effect=stop_all_then_die):
            with self.assertRaises(KeyboardInterrupt):
                self.transfer.run("b")
        self.ingest.poll()  # the host starts again, reads what was spooled meanwhile, and finishes the journal
        # Its SessionEnd says it was told to end, and its server has gone: the journal, not the hook, says it ended.
        self.assertEqual(self.state("served"), "running")
        self.transfer.recover()
        self.wait(lambda: self.prompts() == [("served", CONTINUE)], "the cut-off turn never carried on")
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def moved_and_waiting(self):
        """A chat moved to plan b mid-turn, its continue message still waiting when Relay stops it again."""
        folder = self.serve("gleam")
        self.adopt("busy", folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        self.sessions.settle = 30.0  # its window has only just gone idle
        self.assertEqual(self.transfer.run("b")["moved"], ["busy"])
        self.wait(lambda: self.state("busy") == "idle", "the moved chat never started")
        self.assertEqual([p["status"] for p in self.db.rows("prompts")], ["queued"])

    def test_a_second_move_says_relay_moved_the_chat_before_its_turn_could_carry_on(self):   # Ruling 18
        self.moved_and_waiting()
        self.assertEqual(self.transfer.run("c")["moved"], ["busy"])
        self.assertEqual([p["status"] for p in self.db.rows("prompts")], ["failed"])
        self.assertEqual(self.host_notices(), [
            "Moved to Plan B",
            "Claude's reply in gleam: Fix the coupon bug was cut off by the move and didn't carry on: Relay moved it "
            "again before it could continue. Ask Claude to continue if you still want it.",
            "Moved to Plan C"])

    def test_a_restart_says_relay_restarted_the_chat_before_its_turn_could_carry_on(self):   # Ruling 18
        self.moved_and_waiting()
        self.assertEqual(self.transfer.relaunch()["moved"], ["busy"])
        self.assertEqual([p["status"] for p in self.db.rows("prompts")], ["failed"])
        self.assertEqual(self.host_notices()[1:], [
            "Claude's reply in gleam: Fix the coupon bug was cut off by the move and didn't carry on: Relay restarted "
            "it before it could continue. Ask Claude to continue if you still want it.",
            "Restarted Claude Code on Plan B."])

    def test_a_move_finished_again_judges_a_mark_by_its_first_stop(self):
        folder = self.serve()
        host_fakes.set_mode(self.cfg, hold_turn=True, mark_on_term=True)
        self.window_mid_turn("windowed", folder, "Fix the coupon bug")
        with mock.patch.object(self.plans, "set_current", side_effect=KeyboardInterrupt("host killed")):
            with self.assertRaises(KeyboardInterrupt):  # after the stop, which marked the turn
                self.transfer.run("b")
        time.sleep(1.1)  # the host comes back a while later
        self.transfer.recover()
        self.wait(lambda: self.prompts()[-1:] == [("windowed", CONTINUE)], "the cut-off turn never carried on")

    def test_a_move_carries_a_servers_chat_only_once_its_own_program_is_gone(self):
        timeline = host_fakes.serve_with_chats(self.cfg, linger=2.0)
        folder = self.serve()
        self.adopt("carried", folder, time.time() - 300)
        result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"]), ("done", ["carried"]))
        self.launches("carried", 1)
        rows = [json.loads(line) for line in timeline.read_text().splitlines()]
        (resumed,) = [r["t"] for r in rows if r["kind"] == "start" and r["argv"] == ["--resume", "carried"]]
        writes = [r["t"] for r in rows if r["kind"] == "chat-writes" and r["plan"] == "a"]
        self.assertLess(max(writes), resumed)  # the conversation never had two programs at once

    def test_a_move_waits_for_a_servers_chat_that_names_no_binary(self):   # final review I3
        # A chat its server started may hold only --sdk-url in its arguments: neither the binary's path, which a
        # server's stop waits on, nor the local conversation ID, which holder() looks for. It's the server's all the
        # same, and has ended before the move starts its conversation again.
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, name=host_fakes.SDK_CHAT)
        self.addCleanup(host_fakes.end_chats, timeline)
        self.servers.stop_grace = 1.0
        folder = self.serve()
        self.adopt("carried", folder, time.time() - 300)
        chat = host_fakes.chat_pid(timeline)
        resume, alive_then = self.sessions.resume_remote, []

        def watched(sid, plan_id):
            alive_then.append(alive(chat))
            return resume(sid, plan_id)
        with mock.patch.object(self.sessions, "resume_remote", side_effect=watched), \
                self.assertLogs("relay.host", "INFO") as logged:
            result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"]), ("done", ["carried"]))
        self.assertEqual(alive_then, [False])  # one conversation, one program
        self.assertTrue(any("so Relay ends them" in line for line in logged.output), logged.output)

    def test_a_carried_chat_waits_a_while_for_another_program_to_let_it_go(self):
        folder = self.serve()
        finishing, still_open = "3f1d0c7e-finishing", "9a2b4c6d-still-open"
        for sid in (finishing, still_open):
            self.adopt(sid, folder, time.time() - 60)
        # Another program has each conversation open: one is finishing, the other stays.
        holders = [host_fakes.hold_conversation(self, sid, seconds) for sid, seconds in ((finishing, 1.0),
                                                                                        (still_open, 60))]
        self.transfer.release_wait = 4.0
        with self.assertLogs("relay.host", "WARNING") as logged:
            result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["moved"], result["failed"]), ("failed", [finishing], [still_open]))
        self.assertIn(f"{still_open} is still open in pid {holders[1].pid}", "\n".join(logged.output))
        self.assertEqual(len(self.launches(finishing, 1)), 1)
        time.sleep(0.5)  # a chat started on top of the other program would have logged its launch by now
        self.assertEqual(self.launches(still_open), [])
        self.assertEqual(self.state(still_open), "parked")  # to bring back by hand once it's closed there
        # The chat is named: no screen lists the chats any more.
        notice = [e["data"] for e in self.events("notice") if e["session"] is None][-1]
        self.assertEqual(notice, {"text": "Moved to Plan B · relay couldn't move: Its old program is still running.",
                                  "level": "warn"})

    def test_a_chat_whose_server_wouldnt_stop_is_left_where_it_runs(self):
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        self.adopt("titled", folder, time.time() - 30, ("UserPromptSubmit", {"prompt": "Fix the coupon bug"}))
        with mock.patch.object(self.servers, "stop_all", return_value=["relay"]), \
                self.assertLogs("relay.host", "WARNING") as logged:
            result = self.transfer.run("b")
        self.assertEqual((result["phase"], result["failed"]), ("failed", ["recent", "titled"]))
        self.assertIn("the servers for relay wouldn't stop", logged.output[0])
        time.sleep(0.5)  # a chat started on top of its old program would have logged its launch by now
        self.assertEqual(host_fakes.calls(self.cfg, "session"), [])
        recent = self.db.get("sessions", "recent")
        self.assertEqual((recent["state"], recent["remote"], recent["plan"]), ("idle", "server", "a"))
        notice = [e["data"] for e in self.events("notice") if e["session"] is None][-1]
        self.assertEqual(notice, {"text": "Moved to Plan B · relay and 1 other couldn't move: Its server wouldn't stop.",
                                  "level": "warn"})

    def test_chat_windows_stop_and_only_the_open_ones_come_back(self):
        folder = self.serve()
        for sid in ("fresh", "aged"):
            self.adopt(sid, folder, time.time() - 60)
            set_state(self.db, sid, "parked")  # its server ended it
            self.sessions.resume(sid)  # by hand, as python3 -m Host resume does
        self.wait(lambda: self.state("fresh") == "idle" and self.state("aged") == "idle",
                  "the chat windows never started")
        pids = {sid: self.db.get("sessions", sid)["pid"] for sid in ("fresh", "aged")}
        self.db.upsert("sessions", {"id": "aged", "last_activity": time.time() - 4 * 86400})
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

    def test_a_chat_window_that_dies_during_a_move_comes_back_with_the_move(self):
        folder = self.serve()
        self.adopt("recent", folder, time.time() - 60)
        set_state(self.db, "recent", "parked")  # its server ended it
        self.sessions.resume("recent")
        self.wait(lambda: self.state("recent") == "idle", "the chat window never started")
        tid = self.transfer.begin("b")["id"]
        pid = self.db.get("sessions", "recent")["pid"]
        os.kill(pid, signal.SIGKILL)  # it crashes between the move's two steps
        host_fakes.wait_until(lambda: not alive(pid) and not self.tmux.alive("recent"))
        self.sessions.reap()
        self.assertEqual(self.state("recent"), "parked")  # the move carries it, not the reaper
        self.assertEqual(self.transfer.finish(tid)["moved"], ["recent"])
        self.launches("recent", 2)
        time.sleep(0.5)  # a chat started again would have logged its launch by now
        self.assertEqual([c["env"]["CLAUDE_CONFIG_DIR"] for c in self.launches("recent")],
                         [str(self.cfg.plan_dir(p)) for p in ("a", "b")])

    def test_relaunch_restarts_servers_and_resumes_chats_on_the_same_plan(self):
        folder = self.serve()
        now = time.time()
        self.adopt("recent", folder, now - 3600, ("Stop", {"effort": {"level": "high"}}), model="claude-opus-5-5")
        self.adopt("old", folder, now - 4 * 86400)
        own = host_fakes.chat_window(self.sessions, self.project)
        self.wait(lambda: self.state(own) == "idle", "the session never started")
        with self.assertRaises(HostError) as refused:  # a move needs another plan
            self.transfer.run("a")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         ("Plan A is already the current plan.", 409))
        with self.assertRaises(HostError) as refused:  # and a relaunch never moves anything
            self.transfer.begin("b", relaunch=True)
        self.assertEqual((str(refused.exception), refused.exception.status), ("Plan B isn't the current plan.", 409))
        self.assertEqual(self.db.rows("transfers"), [])
        # Nothing moves, so a plan without room doesn't hold it up: everything carries on where it was.
        self.db.upsert("plans", {"id": "a", "usage": host_fakes.full_until(FUTURE)})
        result = self.transfer.relaunch()
        self.assertEqual((result["target"], result["phase"], result["failed"]), ("a", "done", []))
        self.assertEqual(self.plans.current(), "a")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)
        self.wait_served("a")
        self.assertEqual(self.server_starts(), [str(self.cfg.plan_dir("a"))] * 2)
        # The recent chat carries on in a window of its own, with the effort it ran with (Claude Code doesn't keep
        # that) and the model Claude Code saved with it (it does).
        (launch,) = self.launches("recent", 1)
        self.assertEqual(launch["argv"], ["--resume", "recent", "--remote-control", "--permission-mode",
                                          "bypassPermissions", "--settings", str(self.cfg.rc_settings),
                                          "--effort", "high"])
        self.assertEqual(launch["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        self.assertEqual([c["env"]["CLAUDE_CONFIG_DIR"] for c in self.launches(own, 2)],
                         [str(self.cfg.plan_dir("a"))] * 2)
        self.wait(lambda: self.state("recent") == "idle" and self.state(own) == "idle", "the chats never came back")
        # The one from two days ago ended with its server and stays on disk.
        old = self.db.get("sessions", "old")
        self.assertEqual((old["state"], old["remote"], old["plan"]), ("parked", "server", "a"))
        self.assertEqual(self.launches("old"), [])
        self.assertEqual(self.events("session.moved"), [])
        phases = [(e["data"]["phase"], e["data"]["reason"], e["data"]["target"]) for e in self.events("transfer")]
        self.assertEqual(phases, [("started", "update", "a"), ("done", "update", "a")])
        notice = [e["data"] for e in self.events("notice") if e["session"] is None][-1]
        # A warning, which stays until Charles dismisses it: each server's chat is a new session in Claude's apps.
        self.assertEqual(notice, {"text": "Restarted Claude Code on Plan A. relay continues in a new session with the "
                                          "same name, and Claude shows the old one as archived.", "level": "warn"})


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class DaemonMoveTests(unittest.TestCase):
    """The daemon serving a folder: moves made while it runs (from the app, on a thread of the daemon's own, and from
    the command line), what comes back when it restarts, and chat windows left idle."""

    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.daemon = HostApp(self.cfg)
        for plan_id in ("a", "b"):
            self.daemon.plans.add(plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id)
        self.folder = self.cfg.projects_root / "relay"
        self.folder.mkdir(parents=True)
        self.daemon.folders.add(str(self.folder))
        self.daemon.startup()
        self.served("a")

    def check(self, app=None):
        """The daemon's next look at its servers. Never its /usage probe, whose thread would outlive the test."""
        app = app or self.daemon
        app._last["check"], app._last["usage"] = 0.0, float("inf")
        app.tick()

    def window(self):
        return self.daemon.servers.window(self.daemon.folders.get("relay"))

    def starts(self, kind="rc-start"):
        return [c["env"]["CLAUDE_CONFIG_DIR"] for c in host_fakes.calls(self.cfg, kind)]

    def served(self, plan_id):
        config = str(self.cfg.plan_dir(plan_id))

        def serving():
            self.check()  # it answers each plan's first "Enable Remote Control?"
            return (self.daemon.servers.states()[0]["state"] == "serving" and self.starts()[-1:] == [config]
                    and self.starts("rc-server")[-1:] == [config])
        host_fakes.wait_until(serving, timeout=15, message=f"the folder was never served under plan {plan_id}")

    def state(self, sid):
        return self.daemon.db.get("sessions", sid)["state"]

    def launches(self, sid, count=0):
        """The fake's launch lines for a session, once there are at least `count` of them."""
        found = lambda: [c for c in host_fakes.calls(self.cfg, "session") if c["session"] == sid]
        host_fakes.wait_until(lambda: len(found()) >= count, message=f"{sid} wasn't started {count} times")
        return found()

    def chats(self):
        """Two chats the folder's server runs and two in windows of their own, one of each last active 2 hours ago
        and the other four days ago. The recent served one is mid-turn. The pids of the windows' programs."""
        windows = ("windowed", "windowed-old")
        spool_chat(self.cfg, "served", self.folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Fix the bug"}))
        for sid in ("served-old",) + windows:
            spool_chat(self.cfg, sid, self.folder, time.time() - 60)
        self.daemon.ingest.poll()
        for sid in windows:
            set_state(self.daemon.db, sid, "parked")  # its server ended it
            self.daemon.sessions.resume(sid)  # by hand, as python3 -m Host resume does
        host_fakes.wait_until(lambda: (self.daemon.tick(), {self.state(sid) for sid in windows} == {"idle"})[1],
                              timeout=15, message="the chat windows never started")
        for sid, hours in (("served", 2), ("served-old", 96), ("windowed", 2), ("windowed-old", 96)):
            self.daemon.db.upsert("sessions", {"id": sid, "last_activity": time.time() - hours * 3600})
        return {sid: self.daemon.db.get("sessions", sid)["pid"] for sid in windows}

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

    def test_a_journal_that_cant_be_finished_never_stops_the_folders_being_looked_after(self):   # final review, Minor 2
        tid = self.daemon.transfer.begin("b")["id"]  # a move whose finish fails each time it's tried: a fault of Relay's
        checks = []
        looked = Servers.check

        def look(servers, *args, **kwargs):
            checks.append(servers)
            return looked(servers, *args, **kwargs)
        with mock.patch.object(Transfer, "finish", side_effect=RuntimeError("a fault in finish")), \
                mock.patch.object(Servers, "check", look), self.assertLogs("relay.host", "ERROR") as logged:
            for _ in range(3):
                self.check()
            self.assertEqual((self.daemon.servers.states()[0]["state"], self.starts()), (
                "serving", [str(self.cfg.plan_dir("a"))]))  # its server serves on, under the plan it had
            restarted = HostApp(self.cfg)
            restarted.startup()  # nor a host's start
        self.assertEqual(len([c for c in checks if c is self.daemon.servers]), 3)
        self.assertIn(restarted.servers, checks)
        self.assertIn("a fault in finish", "\n".join(logged.output))
        notices = [e["data"] for e in self.daemon.db.events_after(0, 100000) if e["type"] == "notice"]
        self.assertEqual(notices, [{"level": "warn", "text": (
            "Relay couldn't finish moving to Plan B. It tries again every few seconds, and looks after the folders "
            "meanwhile. Relay Host's log says why.")}])
        # Once finish works again, the next check finishes the journal, and a journal stuck later is told of afresh.
        self.check()
        self.assertIsNotNone(self.daemon.db.get("transfers", tid)["finished"])
        self.assertIsNone(self.daemon.db.setting(daemon.STUCK))
        self.served("b")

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
            self.daemon.tmux.kill_window(self.window())  # the move has stopped the server
            self.check()
            self.assertNotIn(self.window(), self.daemon.tmux.windows())
        finally:
            done.set()
            thread.join()
        self.check()
        self.assertIn(self.window(), self.daemon.tmux.windows())

    def settings_hash(self):
        return hashlib.sha256(self.cfg.rc_settings.read_bytes()).hexdigest()

    def carried_on(self, app, sid):
        """The chat came back in a window of its own under plan a, and its cut-off turn carried on there."""
        prompts = lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt") if c["env"]["RELAY_SESSION"] == sid]
        host_fakes.wait_until(lambda: (self.check(app), prompts() == [CONTINUE])[1], timeout=20,
                              message="the cut-off turn never carried on")
        (launch,) = self.launches(sid, 1)
        self.assertEqual((launch["argv"][:3], launch["env"]["CLAUDE_CONFIG_DIR"]),
                         (["--resume", sid, "--remote-control"], str(self.cfg.plan_dir("a"))))

    def relaunched_for_settings(self, app):
        (journal,) = app.db.rows("transfers")
        self.assertEqual((journal["phase"], journal["data"]["reason"], journal["data"]["relaunch"]),
                         ("done", "settings", True))
        events = [e["data"] for e in app.db.events_after(0, 100000) if e["type"] == "transfer"]
        self.assertEqual([(e["phase"], e["reason"], e["relaunch"]) for e in events],
                         [("started", "settings", True), ("done", "settings", True)])
        notice = [e["data"] for e in app.db.events_after(0, 100000) if e["type"] == "notice" and not e["session"]]
        self.assertTrue(notice[-1]["text"].startswith("Restarted Claude Code on Plan A for a settings change."),
                        notice[-1])

    def test_a_host_whose_remote_control_settings_changed_starts_the_folders_again(self):
        # A deploy changes what rc-settings.json holds. Each running server keeps the file's hash from its start and
        # would start no more chats, so with nothing under way the folders start again with the new file at once.
        spool_chat(self.cfg, "quiet", self.folder, time.time() - 60)
        self.daemon.ingest.poll()
        before = self.settings_hash()
        deploy = mock.patch.object(overlay, "QUICK_TIMEOUT", overlay.QUICK_TIMEOUT + 1)
        with deploy:
            restarted = HostApp(self.cfg)
            restarted.startup()
        after = self.settings_hash()
        self.assertNotEqual(after, before)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)
        self.assertEqual([c["settings"] for c in host_fakes.calls(self.cfg, "rc-start")], [before, after])
        with deploy:
            self.assertTrue(overlay.rc_settings_current(self.cfg))
        self.relaunched_for_settings(restarted)

    def test_a_host_whose_settings_changed_mid_turn_waits_for_the_turn_to_end(self):   # 2026-12-03
        # A deploy never cuts work: the servers run on, on the file they started with, which stays as it is until
        # the turn ends. Then the folders start again with the new file.
        spool_chat(self.cfg, "busy", self.folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Ship it"}))
        self.daemon.ingest.poll()
        before = self.settings_hash()
        deploy = mock.patch.object(overlay, "QUICK_TIMEOUT", overlay.QUICK_TIMEOUT + 1)
        with deploy, self.assertLogs("relay.host", "INFO") as logged:
            restarted = HostApp(self.cfg)
            restarted.startup()
            for _ in range(2):
                self.check(restarted)
            self.assertEqual((self.settings_hash(), host_fakes.calls(self.cfg, "rc-stop")), (before, []))
            self.assertTrue(restarted.db.setting(daemon.SETTINGS_WAIT))
            set_state(restarted.db, "busy", "idle")  # the turn ends
            self.check(restarted)
            self.assertTrue(overlay.rc_settings_current(self.cfg))
        self.assertIn("INFO:relay.host:rc-settings.json changed, so the folders start again with it once no turn or "
                      "background work is under way in: busy", logged.output)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)
        self.assertEqual([c["settings"] for c in host_fakes.calls(self.cfg, "rc-start")], [before, self.settings_hash()])
        self.assertIsNone(restarted.db.setting(daemon.SETTINGS_WAIT))
        self.relaunched_for_settings(restarted)

    def test_a_refusal_while_the_new_settings_wait_puts_back_the_file_the_servers_run_on(self):   # 2026-12-03 review 3
        # The servers run on the file the host's start found while their restart waits for the turn. A chat in bypass
        # mode changes it, so the folder refuses a chat: Relay puts that file back, never its new one, which every
        # server would refuse. The folder takes chats again, and the wait goes on for the turn.
        spool_chat(self.cfg, "busy", self.folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Ship it"}))
        self.daemon.ingest.poll()
        found = self.cfg.rc_settings.read_bytes()
        deploy = mock.patch.object(overlay, "QUICK_TIMEOUT", overlay.QUICK_TIMEOUT + 1)
        with deploy, self.assertLogs("relay.host", "INFO") as logged:
            restarted = HostApp(self.cfg)
            restarted.startup()
            self.check(restarted)
            self.assertEqual(restarted.db.setting(daemon.SETTINGS_WAIT)["held"], found.decode())
            self.cfg.rc_settings.write_bytes(found + b"\n")  # a chat in bypass mode edits it
            host_fakes.ask_for_chat(self.cfg, "relay")
            host_fakes.wait_until(self.refusing)
            for _ in range(2):
                self.check(restarted)
            self.assertEqual(self.cfg.rc_settings.read_bytes(), found)
            self.assertEqual((restarted.servers.refusing(), host_fakes.calls(self.cfg, "rc-stop")), ([], []))
            self.assertTrue(restarted.db.setting(daemon.SETTINGS_WAIT))
            host_fakes.ask_for_chat(self.cfg, "relay")
            self.assertEqual(len(host_fakes.calls(self.cfg, "rc-chat")), 1)  # the folder takes chats again
            set_state(restarted.db, "busy", "idle")  # the turn ends: now the folders start again with the new file
            self.check(restarted)
            self.assertTrue(overlay.rc_settings_current(self.cfg))
        self.assertIn("WARNING:relay.host:the servers for relay refused chats: rc-settings.json had changed, so Relay "
                      "put the file they run on back", logged.output)
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-stop")), 1)
        self.assertIsNone(restarted.db.setting(daemon.SETTINGS_WAIT))

    def refusing(self):
        """The folder's server says it refused a chat: its settings file changed after it started."""
        return self.daemon.tmux.capture(self.window(), lines=0, join=True).count(
            "has changed since Remote Control started")

    def busy_chat(self):
        """A chat of the folder's server, its turn under way."""
        spool_chat(self.cfg, "busy", self.folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Ship it"}))
        self.daemon.ingest.poll()
        self.assertEqual(self.state("busy"), "running")

    def held_to_other_bytes(self):
        """The folder's server started while a chat in bypass mode had changed rc-settings.json, so it's held to that
        file. Relay then put its own bytes back, as when another server refused a chat: this one refuses every chat
        from now on, which only starting it again cures."""
        written = self.cfg.rc_settings.read_bytes()
        self.cfg.rc_settings.write_bytes(written + b"\n")
        (server,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(server["pid"], signal.SIGKILL)  # it crashes, and the daemon starts it again on the file as it is
        host_fakes.wait_until(lambda: (self.check(), len(self.starts()) == 2)[1], timeout=20,
                              message="the server never started again")
        self.served("a")
        self.assertTrue(overlay.write_rc_settings(self.cfg))
        host_fakes.ask_for_chat(self.cfg, "relay")
        host_fakes.wait_until(self.refusing)

    def started_again(self):
        """The folder's server started a third time, and serves."""
        host_fakes.wait_until(lambda: len(self.starts()) == 3, message="the folder never started again")
        self.served("a")

    def test_a_settings_file_a_chat_changed_is_put_back_and_nothing_starts_again(self):
        self.busy_chat()
        written = self.cfg.rc_settings.read_bytes()
        self.cfg.rc_settings.write_bytes(written + b"\n")  # a chat in bypass mode edits it
        host_fakes.ask_for_chat(self.cfg, "relay")  # and the next chat Charles starts in the folder fails
        host_fakes.wait_until(self.refusing)
        with self.assertLogs("relay.host", "WARNING"):
            self.check()  # Relay's bytes go back: the server, started on them, takes chats again
        self.assertEqual(self.cfg.rc_settings.read_bytes(), written)
        self.assertEqual((len(self.starts()), host_fakes.calls(self.cfg, "rc-stop"), self.daemon.db.rows("transfers")),
                         (1, [], []))
        self.assertEqual((self.state("busy"), self.daemon.servers.states()[0]["state"]), ("running", "serving"))
        host_fakes.ask_for_chat(self.cfg, "relay")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-chat")), 1)
        for _ in range(2):
            self.check()
        self.assertEqual((len(self.starts()), self.daemon.servers.refusing()), (1, []))

    def test_a_server_that_still_refuses_starts_again_once_no_turn_is_under_way(self):
        self.busy_chat()
        self.held_to_other_bytes()
        with self.assertLogs("relay.host", "WARNING"):
            self.check()
        # The turn under way runs on, and the folder says it takes no new chats until it starts again.
        for _ in range(2):
            self.check()
        folder = self.daemon.servers.states()[0]
        self.assertEqual((len(self.starts()), folder["state"], folder["url"]), (2, "starting", None))
        self.assertIn("new chats here fail until Relay starts it again", folder["detail"])
        self.assertEqual(self.daemon.db.rows("transfers"), [])
        spool_chat_hook(self.cfg, "busy", "Stop", last_assistant_message="Shipped.")
        self.daemon.ingest.poll()
        self.assertEqual(self.state("busy"), "idle")
        self.check()  # no turn is under way: the folders start again, their chats carried
        self.started_again()
        self.assertEqual(host_fakes.calls(self.cfg, "rc-start")[-1]["settings"], self.settings_hash())
        host_fakes.ask_for_chat(self.cfg, "relay")
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-chat")), 1)
        self.relaunched_for_settings(self.daemon)
        self.assertEqual(self.daemon.servers.refusing(), [])

    def test_a_pending_restart_outlasts_another_edit_of_the_settings(self):
        # While the restart waits for the turn under way, the file is edited again, by that same chat say. Relay puts
        # its own bytes back, which can't cure a server started on other bytes: the restart stays pending.
        self.busy_chat()
        self.held_to_other_bytes()
        with self.assertLogs("relay.host", "WARNING"):
            self.check()
        self.cfg.rc_settings.write_bytes(self.cfg.rc_settings.read_bytes() + b"\n")
        with self.assertLogs("relay.host", "WARNING"):
            self.check()
        self.assertTrue(overlay.rc_settings_current(self.cfg))
        for _ in range(2):
            self.check()
        folder = self.daemon.servers.states()[0]
        self.assertEqual((len(self.starts()), folder["state"], folder["url"], self.daemon.servers.refusing()),
                         (2, "starting", None, ["relay"]))
        self.assertIn("new chats here fail until Relay starts it again", folder["detail"])
        spool_chat_hook(self.cfg, "busy", "Stop", last_assistant_message="Shipped.")
        self.daemon.ingest.poll()
        self.check()  # the turn ended: the folders start again
        self.started_again()
        self.assertEqual(self.daemon.servers.refusing(), [])

    def test_putting_the_settings_back_marks_the_servers_started_on_other_bytes(self):
        # A second folder's server crashed while a chat had the file edited, and started again on that file. When
        # another folder's server refuses a chat and Relay puts its own bytes back, that one is held to the old ones:
        # it waits to start again at once, without a chat of Charles's having to fail there first.
        other = self.cfg.projects_root / "gleam"
        other.mkdir()
        self.daemon.folders.add(str(other))
        states = lambda: [f["state"] for f in self.daemon.servers.states()]  # gleam, then relay
        host_fakes.wait_until(lambda: (self.check(), states() == ["serving", "serving"])[1], timeout=20,
                              message="gleam was never served")
        self.busy_chat()
        self.cfg.rc_settings.write_bytes(self.cfg.rc_settings.read_bytes() + b"\n")
        gleam_starts = lambda: [c for c in host_fakes.calls(self.cfg, "rc-start") if c["cwd"] == str(other)]
        (server,) = [c for c in host_fakes.calls(self.cfg, "rc-server") if c["cwd"] == str(other)]
        os.kill(server["pid"], signal.SIGKILL)
        host_fakes.wait_until(lambda: (self.check(), len(gleam_starts()) == 2 and states() == ["serving"] * 2)[1],
                              timeout=20, message="gleam's server never started again")
        host_fakes.ask_for_chat(self.cfg, "relay")  # relay's server started on Relay's bytes: it refuses
        host_fakes.wait_until(self.refusing)
        with self.assertLogs("relay.host", "WARNING"):
            self.check()
        self.assertTrue(overlay.rc_settings_current(self.cfg))
        gleam, relay = self.daemon.servers.states()
        self.assertEqual((relay["state"], gleam["state"], gleam["url"], self.daemon.servers.refusing()),
                         ("serving", "starting", None, ["gleam"]))
        host_fakes.ask_for_chat(self.cfg, "gleam")  # it is held to the old bytes
        host_fakes.ask_for_chat(self.cfg, "relay")  # and relay takes chats again
        self.assertEqual(len(host_fakes.calls(self.cfg, "rc-chat")), 1)

    def test_a_server_a_restart_cant_stop_is_left_for_the_next_host_start(self):   # Ruling 25
        self.held_to_other_bytes()
        with mock.patch.object(self.daemon.servers, "_family", return_value=None), \
                mock.patch.object(daemon, "RESTART_RETRY", 0.5), self.assertLogs("relay.host", "WARNING"):
            self.check()  # the folders start again, but this one's server won't stop
            for _ in range(3):  # each past the retry: the whole mini isn't started again for it
                time.sleep(0.6)
                self.check()
        self.assertEqual([j["data"]["stuckServers"] for j in self.daemon.db.rows("transfers")], [["relay"]])
        folder = self.daemon.servers.states()[0]
        self.assertEqual((folder["state"], folder["url"], folder["detail"]), (
            "error", None, "Its server wouldn't stop to take Relay's settings, so new chats here fail. Restart Relay "
                           "Host on the mini to try again: python3 -m Host install"))
        self.check()
        self.assertEqual(self.daemon.servers.states()[0]["state"], "error")
        self.assertEqual((len(self.starts()), self.daemon.servers.refusing()), (2, []))
        # The host starts again, and tries once more.
        restarted = HostApp(self.cfg)
        with self.assertLogs("relay.host", "WARNING"):
            restarted.startup()
        self.assertEqual(len(restarted.db.rows("transfers")), 2)
        host_fakes.wait_until(lambda: len(self.starts()) == 3, message="the folder never started again")
        host_fakes.wait_until(lambda: (self.check(restarted), restarted.servers.states()[0]["state"] == "serving")[1],
                              timeout=20, message="the folder was never served again")

    def test_refusals_wait_while_another_thread_holds_the_servers(self):
        # A folder's removal holds Servers.lock while its server stops, which can take a minute. The refusals wait
        # for the next check, rather than hold the daemon up or meet a folder half removed.
        self.cfg.rc_settings.write_bytes(self.cfg.rc_settings.read_bytes() + b"\n")
        host_fakes.ask_for_chat(self.cfg, "relay")
        host_fakes.wait_until(self.refusing)
        with self.assertLogs("relay.host", "WARNING"):
            self.daemon.servers.check()  # the refusal is seen
        holding, done = threading.Event(), threading.Event()

        def hold():
            with self.daemon.servers.lock:
                holding.set()
                done.wait(10)
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            holding.wait(5)
            began = time.monotonic()
            self.daemon.settle_restarts()
            self.assertLess(time.monotonic() - began, 1.0)
            self.assertFalse(overlay.rc_settings_current(self.cfg))  # nothing done in this round
        finally:
            done.set()
            thread.join()
        with self.assertLogs("relay.host", "WARNING"):
            self.daemon.settle_restarts()
        self.assertEqual((overlay.rc_settings_current(self.cfg), self.daemon.servers.refusing()), (True, []))

    def test_a_restart_for_a_refused_chat_asks_and_goes_only_when_charles_says(self):   # 2026-12-03
        # The turn under way holds it however long, and Charles is asked at once, as new chats in the folder fail.
        self.busy_chat()
        self.held_to_other_bytes()
        with self.assertLogs("relay.host", "WARNING") as logged:
            for _ in range(3):
                self.check()
            self.assertEqual(len(self.starts()), 2)
            asked = [e for e in self.daemon.db.events_after(0, 100000) if e["type"] == "notice"
                     and (e["data"] or {}).get("action") == "restart"]
            self.assertEqual(len(asked), 1)
            self.assertTrue(asked[0]["data"]["text"].startswith("New chats in relay fail until its server restarts"))
            self.daemon.restart_now()
            self.check()
        self.started_again()
        self.assertTrue(any("Charles chose to restart now" in line for line in logged.output), logged.output)
        self.relaunched_for_settings(self.daemon)

    def test_a_restart_for_a_refused_chat_that_fails_is_tried_again(self):
        self.held_to_other_bytes()
        relaunch = self.daemon.transfer.relaunch
        refused = [HostError("A transfer is already running.", 409)]

        def failing_once(**kwargs):
            if refused:
                raise refused.pop()
            return relaunch(**kwargs)
        with mock.patch.object(self.daemon.transfer, "relaunch", side_effect=failing_once), \
                mock.patch.object(daemon, "RESTART_RETRY", 0.5), self.assertLogs("relay.host", "WARNING"):
            self.check()
            self.assertEqual((len(self.starts()), self.daemon.servers.refusing()), (2, ["relay"]))
            self.assertEqual(self.daemon.servers.states()[0]["state"], "starting")  # never shown as serving
            self.check()
            self.assertEqual(len(self.starts()), 2)  # not before the retry is due
            time.sleep(0.6)
            self.check()
        self.started_again()
        self.assertEqual(self.daemon.servers.refusing(), [])

    def test_a_new_claude_code_starts_only_the_servers_again(self):   # Ruling 35
        # "Restart each server once it has no running chat. Resumes and new servers use the new version straight
        # away." The servers' chats carry on in windows of their own on it; each chat window runs on, on the release
        # it started with, until its next resume.
        pids = self.chats()
        set_state(self.daemon.db, "served", "idle")  # no turn under way: a release never cuts one
        release = host_fakes.install_claude(self.cfg, "2.1.340")
        self.daemon.updater._pin("2.1.340", release)  # it passed its check: every launch runs it from now on
        host_fakes.wait_until(lambda: (self.check(), self.daemon.db.rows("transfers", "finished IS NOT NULL"))[1],
                              timeout=30, message="the servers never started again")
        (journal,) = self.daemon.db.rows("transfers")
        self.assertEqual((journal["phase"], journal["data"]["reason"]), ("done", "update"))
        self.assertEqual([entry["id"] for entry in journal["data"]["sessions"]], ["served", "served-old"])
        self.assertTrue(all(alive(pid) for pid in pids.values()))
        self.assertEqual([len(self.launches(sid)) for sid in ("windowed", "windowed-old")], [1, 1])
        self.served("a")
        self.assertIn(str(release), self.daemon.tmux.started_with(self.window()))
        self.assertEqual(len(self.launches("served", 1)), 1)  # the server's chat still open, in a window,
        self.assertIn(str(release), self.daemon.tmux.started_with("served"))  # on the new release
        self.assertEqual((self.state("served-old"), self.launches("served-old")), ("parked", []))
        self.assertFalse(self.daemon.updater.rollout_pending())
        notices = [e["data"] for e in self.daemon.db.events_after(0, 100000) if e["type"] == "notice"]
        self.assertEqual(notices, [{"level": "warn", "text": (  # its version, and where the server's chat went
            "Restarted Claude Code 2.1.340 on Plan A. relay: Fix the bug continues in a new session with the same name, "
            "and Claude shows the old one as archived.")}])

    def test_a_release_held_only_by_background_work_asks_and_goes_when_charles_says(self):   # 2026-12-03
        # A dev server Claude left running in a server's chat, and no turn: the release waits for it however long,
        # asks Charles after RESTART_ASK, and goes when he chooses Restart now. Its notice then names the chat whose
        # work it stopped, and stays until he dismisses it.
        self.chats()
        set_state(self.daemon.db, "served", "idle")
        host_fakes.run_in_background(Path(self.daemon.db.get("sessions", "served")["transcript"]), "b-dev-server")
        self.daemon.updater._pin("2.1.340", host_fakes.install_claude(self.cfg, "2.1.340"))
        now = time.time()
        with self.assertLogs("relay.host", "INFO"):
            for later in (0, daemon.RESTART_ASK, 7 * 24 * 3600):
                self.daemon.settle_restarts(now + later)
                self.assertEqual(self.daemon.db.rows("transfers"), [])
            self.daemon.restart_now()
            self.daemon.settle_restarts(now + 7 * 24 * 3600 + 1)
            self.daemon.settle_restarts(now + 7 * 24 * 3600 + 2)  # it has gone out: nothing more
        (journal,) = self.daemon.db.rows("transfers")
        self.assertEqual((journal["phase"], journal["data"]["reason"]), ("done", "update"))
        self.assertEqual({entry["id"]: entry["background"] for entry in journal["data"]["sessions"]},
                         {"served": True, "served-old": False})
        asked, done = [e["data"] for e in self.daemon.db.events_after(0, 100000) if e["type"] == "notice"]
        self.assertEqual((asked["level"], asked["action"]), ("warn", "restart"))
        self.assertEqual(done, {"level": "warn", "text": (
            "Restarted Claude Code 2.1.340 on Plan A. relay: Fix the bug continues in a new session with the same name, "
            "and Claude shows the old one as archived. The restart stopped background work in relay: Fix the bug, so "
            "Relay is asking Claude there to restart it.")})

    def test_a_mini_restart_brings_back_the_chats_from_the_last_day(self):   # Review Focus 5
        pids = self.chats()
        spool_chat(self.cfg, "restored", self.folder, time.time() - 60)  # one its server will bring back itself
        self.daemon.ingest.poll()
        self.daemon.db.upsert("sessions", {"id": "restored", "last_activity": time.time() - 2 * 3600})
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()  # the mini restarts
        host_fakes.wait_until(lambda: not any(alive(pid) for pid in pids.values()))
        host_fakes.set_mode(self.cfg, rc_ready_after=2.0)  # its network takes a while
        restarted = HostApp(self.cfg)
        restarted.revive_grace = 1.0
        restarted.startup()
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir("a"))] * 2)  # the server started again
        # The chat window from 2 hours ago carries on at once, in Remote Control under the current plan.
        launch = self.launches("windowed", 2)[-1]
        self.assertEqual(launch["argv"][:3], ["--resume", "windowed", "--remote-control"])
        self.assertEqual(launch["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))
        # The server's own chats wait for it: a server started again brings back its recent chats itself, and each
        # reports starting. Once it has served a while, the one it didn't bring back comes back in a window, and
        # the turn the restart cut off carries on.
        self.assertEqual(self.launches("served"), [])
        deadline = time.monotonic() + 1.5  # longer than the grace, but the server isn't serving yet
        while time.monotonic() < deadline:
            self.check(restarted)
            time.sleep(0.1)
        self.assertEqual(self.launches("served"), [])
        spool_chat(self.cfg, "restored", self.folder, time.time())
        prompts = lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                           if c["env"]["RELAY_SESSION"] == "served"]
        host_fakes.wait_until(lambda: (self.check(restarted), prompts() == [CONTINUE])[1], timeout=20,
                              message="the continue message never arrived")
        for _ in range(3):
            self.check(restarted)
        (launch,) = self.launches("served")
        self.assertEqual((launch["argv"][:3], launch["env"]["CLAUDE_CONFIG_DIR"]),
                         (["--resume", "served", "--remote-control"], str(self.cfg.plan_dir("a"))))
        row = self.daemon.db.get("sessions", "served")
        self.assertEqual((row["remote"], row["plan"]), ("window", "a"))
        restored = self.daemon.db.get("sessions", "restored")
        self.assertEqual((restored["remote"], restored["state"], self.launches("restored")), ("server", "idle", []))
        # The ones from four days ago stay on disk, ended, for Resume by hand.
        time.sleep(0.5)  # a chat started again would have logged its launch by now
        for sid, count in (("served-old", 0), ("windowed-old", 1)):
            with self.subTest(sid=sid):
                self.assertEqual(self.state(sid), "parked")
                self.assertEqual(len(self.launches(sid)), count)

    def test_a_server_that_dies_on_its_own_hands_back_its_chats(self):
        self.daemon.revive_grace = 1.0
        time.sleep(1.1)
        self.check()  # its server has served past the grace since the host started: nothing to bring back
        spool_chat(self.cfg, "busy", self.folder, time.time(), ("UserPromptSubmit", {"prompt": "Ship it"}))
        for sid in ("calm", "old"):
            spool_chat(self.cfg, sid, self.folder, time.time())
        self.daemon.ingest.poll()
        self.daemon.db.upsert("sessions", {"id": "old", "last_activity": time.time() - 4 * 86400})
        (server,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(server["pid"], signal.SIGKILL)  # it crashes, its chats with it, and no hook says so
        prompts = lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                           if c["env"]["RELAY_SESSION"] == "busy"]
        host_fakes.wait_until(lambda: (self.check(), prompts() == [CONTINUE])[1], timeout=20,
                              message="the cut-off turn never carried on")
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir("a"))] * 2)  # its server started again
        # Once that server had served a while, its recent chats came back in windows of their own.
        for sid in ("busy", "calm"):
            with self.subTest(sid=sid):
                (launch,) = self.launches(sid, 1)
                self.assertEqual(launch["argv"][:3], ["--resume", sid, "--remote-control"])
        self.assertEqual(self.daemon.db.get("sessions", "calm")["remote"], "window")
        # The one from four days ago rests, and Resume brings it back by hand.
        self.assertEqual(self.state("old"), "parked")
        self.daemon.sessions.resume("old")
        self.assertEqual(len(self.launches("old", 1)), 1)

    def test_what_a_server_that_died_left_running_ends_before_its_chats_come_back(self):   # final review I3
        # A server that crashes can leave a chat of its running out of its pane, sending no more hooks: Relay ends it
        # before its folder's chats come back in windows of their own, so no conversation runs twice.
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, name=host_fakes.SDK_CHAT)
        self.addCleanup(host_fakes.end_chats, timeline)
        self.daemon.revive_grace = 1.0
        (first,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(first["pid"], signal.SIGKILL)  # the next server Relay starts runs a chat of its own
        host_fakes.wait_until(lambda: (self.check(), len(self.starts("rc-server")) == 2 and
                                       self.daemon.servers.states()[0]["state"] == "serving")[1],
                              timeout=20, message="the folder was never served again")
        orphan = host_fakes.chat_pid(timeline)
        spool_chat(self.cfg, "busy", self.folder, time.time(), ("UserPromptSubmit", {"prompt": "Ship it"}))
        for _ in range(3):
            self.check()  # each look notes what the server runs
        (_, second) = host_fakes.calls(self.cfg, "rc-server")
        resume, seen = self.daemon.sessions.resume_remote, []

        def watched(sid, plan_id):
            seen.append((sid, alive(orphan)))
            return resume(sid, plan_id)
        with mock.patch.object(self.daemon.sessions, "resume_remote", side_effect=watched), \
                mock.patch.object(servers, "END_WAIT", 0.5), self.assertLogs("relay.host", "INFO") as logged:
            os.kill(second["pid"], signal.SIGKILL)  # it crashes too, and its chat runs on without it
            host_fakes.wait_until(lambda: (self.check(), seen)[1], timeout=30, message="the chat never came back")
        self.assertEqual(seen, [("busy", False)])
        self.assertTrue(any("ended unseen and left a program running, so Relay ends it" in line
                            for line in logged.output), logged.output)
        prompts = lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                           if c["env"]["RELAY_SESSION"] == "busy"]
        host_fakes.wait_until(lambda: (self.check(), prompts() == [CONTINUE])[1], timeout=20,
                              message="the cut-off turn never carried on")

    def test_what_a_server_that_died_left_running_runs_on_while_its_background_work_does(self):   # 2026-12-03 review 4
        # Ending what it left would stop the chat's agent for good, which Relay never does on its own: the folder's
        # chats wait however long that takes, and Charles is told once. Once the agent ends, what the server left is
        # ended, the chat comes back in a window of its own, and the warning comes off.
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, name=host_fakes.SDK_CHAT)
        self.addCleanup(host_fakes.end_chats, timeline)
        self.daemon.revive_grace = 1.0
        (first,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(first["pid"], signal.SIGKILL)  # the next server Relay starts runs a chat of its own
        host_fakes.wait_until(lambda: (self.check(), len(self.starts("rc-server")) == 2 and
                                       self.daemon.servers.states()[0]["state"] == "serving")[1],
                              timeout=20, message="the folder was never served again")
        orphan = host_fakes.chat_pid(timeline)
        spool_chat(self.cfg, "reels", self.folder, time.time(), ("UserPromptSubmit", {"prompt": "Cut the reel"}))
        for _ in range(3):
            self.check()  # each look notes what the server runs
        transcript = Path(self.daemon.db.get("sessions", "reels")["transcript"])
        host_fakes.run_in_background(transcript, "a71a32e2b6", agent=True)
        spool_chat_hook(self.cfg, "reels", "Stop", last_assistant_message="The agent is cutting it.")
        (_, second) = host_fakes.calls(self.cfg, "rc-server")
        with mock.patch.object(servers, "END_WAIT", 0.5), self.assertLogs("relay.host", "INFO") as logged:
            os.kill(second["pid"], signal.SIGKILL)  # it crashes too, and its chat runs on without it
            host_fakes.wait_until(lambda: (self.check(), len(self.starts("rc-server")) == 3)[1], timeout=20,
                                  message="the folder was never served again")
            for _ in range(15):  # revive_grace many times over
                self.check()
                time.sleep(0.2)
            self.assertTrue(alive(orphan))
            self.assertEqual(self.launches("reels"), [])
            told = [e for e in self.daemon.db.events_after(0, 100000) if e["type"] == "notice"
                    and "runs on without it" in e["data"]["text"]]
            self.assertEqual([e["data"] for e in told], [{"level": "warn", "text": (
                "The Remote Control server for relay stopped, but this work runs on without it: relay: Cut the reel "
                "(background work). Relay brings that chat back in a window of its own once the work is done, and "
                "Claude's apps show it disconnected until then.")}])
            host_fakes.background_done(transcript, "a71a32e2b6")
            host_fakes.wait_until(lambda: (self.check(), self.launches("reels"))[1], timeout=30,
                                  message="the chat never came back")
        self.assertFalse(alive(orphan))
        self.assertIn(told[0]["seq"], [e["data"]["seq"] for e in self.daemon.db.events_after(0, 100000)
                                        if e["type"] == "notice.dismissed"])
        self.assertTrue(any("ended unseen and left a program running, so Relay ends it" in line
                            for line in logged.output), logged.output)

    def test_what_a_server_that_died_left_running_comes_back_though_it_says_it_was_told_to_end(self):   # review I1
        # A real chat runs its hooks: SessionStart as its server starts it, and SessionEnd "other" when Relay ends what
        # a crashed server left running (SIGTERM), as 2.1.330 does, while the folder's next server serves. That server
        # never ran them, so each comes back as its turn has it: one Claude had begun to answer carries on, one Claude
        # hadn't begun to answer comes back without it and Charles is told, and one at rest comes back as it was.
        sessions = ("busy", "asked", "calm")
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, sessions=sessions)
        self.addCleanup(host_fakes.end_chats, timeline)
        self.daemon.revive_grace = 1.0
        (first,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(first["pid"], signal.SIGKILL)  # the next server Relay starts runs the three
        host_fakes.wait_until(lambda: (self.check(), all(self.daemon.db.get("sessions", sid) for sid in sessions))[1],
                              timeout=20, message="the server's chats never started")
        for sid, prompt in (("busy", "Ship it"), ("asked", "Fix the login screen"), ("calm", "Check the build")):
            transcript = self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl"
            spool_chat_hook(self.cfg, sid, "UserPromptSubmit", prompt=prompt)
            host_fakes.begin_turn(transcript, prompt, replied=sid != "asked")
            if sid == "calm":
                host_fakes.finish_turn(transcript, "The build is green")
                spool_chat_hook(self.cfg, sid, "Stop", last_assistant_message="The build is green")
        for _ in range(3):
            self.check()  # each look notes what the server runs
        self.assertEqual([self.state(sid) for sid in sessions], ["running", "running", "idle"])
        noted = lambda kind: [row for row in map(json.loads, timeline.read_text().splitlines()) if row["kind"] == kind]
        orphans = [row["pid"] for row in noted("chat") if row.get("session")]
        (_, second) = host_fakes.calls(self.cfg, "rc-server")
        resume, seen = self.daemon.sessions.resume_remote, []

        def watched(sid, plan_id):
            seen.append((sid, any(map(alive, orphans))))
            return resume(sid, plan_id)
        with mock.patch.object(self.daemon.sessions, "resume_remote", side_effect=watched), \
                self.assertLogs("relay.host", "INFO") as logged:
            os.kill(second["pid"], signal.SIGKILL)  # it crashes too, and its chats run on without it
            host_fakes.wait_until(lambda: (self.check(), len(seen) == len(sessions) or
                                           not any(self.state(sid) in LIVE_STATES for sid in sessions))[1],
                                  timeout=30, message="the chats neither came back nor rested")
        self.assertEqual(sorted(seen), [("asked", False), ("busy", False), ("calm", False)],
                         {sid: self.state(sid) for sid in sessions})
        self.assertTrue(any("left 3 programs running, so Relay ends them" in line for line in logged.output),
                        logged.output)
        self.assertEqual(sorted(row["session"] for row in noted("chat-ended")), sorted(sessions))  # each said "other"
        prompts = lambda sid: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                               if c["env"]["RELAY_SESSION"] == sid]
        host_fakes.wait_until(lambda: (self.check(), prompts("busy") == [CONTINUE])[1], timeout=20,
                              message="the cut-off turn never carried on")
        self.assertEqual((prompts("asked"), prompts("calm")), ([], []))
        (told,) = self.host_notices()
        self.assertIn("ended before Claude answered its last prompt, so Relay didn't send it on", told)

    def served_chats(self, *sessions):
        """The folder's server runs a chat for each of these conversations, as Claude's apps asked it for them: each
        runs its hooks, SessionStart as it starts and SessionEnd "other" once it's told to end, as 2.1.332 does, and
        Relay has adopted each. The timeline of what they did."""
        timeline = host_fakes.serve_with_chats(self.cfg, linger=None, sessions=sessions)
        self.addCleanup(host_fakes.end_chats, timeline)
        (first,) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(first["pid"], signal.SIGKILL)  # the next server Relay starts runs them
        host_fakes.wait_until(lambda: (self.check(), all(self.daemon.db.get("sessions", sid) for sid in sessions)
                                       and self.daemon.servers.states()[0]["state"] == "serving")[1],
                              timeout=20, message="the server's chats never started")
        return timeline

    @staticmethod
    def noted(timeline, kind):
        return [row for row in map(json.loads, timeline.read_text().splitlines()) if row["kind"] == kind]

    def test_a_server_stopped_gently_mid_turn_brings_its_chats_back_once(self):   # G1
        # kill -TERM of a server mid-turn, by anyone but Relay: 2.1.332 ends its chats first, each running SessionEnd
        # "other" while their server still runs, then exits a second or two later. Its chats ended because their
        # server stopped, so they come back as from any server that died: once each, as one program, the turn Claude
        # had begun to answer carried on and the one it hadn't told of.
        sessions = ("busy", "asked")
        timeline = self.served_chats(*sessions)
        host_fakes.set_mode(self.cfg, rc_exit_after_chats=2.0)  # a second on the mini; two here, for a slow test Mac
        self.daemon.revive_grace = 1.0
        for sid, prompt in (("busy", "Ship it"), ("asked", "Fix the login screen")):
            spool_chat_hook(self.cfg, sid, "UserPromptSubmit", prompt=prompt)
            host_fakes.begin_turn(self.cfg.plan_dir("a") / "projects" / "fake-project" / f"{sid}.jsonl", prompt,
                                  replied=sid == "busy")
        self.check()
        self.assertEqual([self.state(sid) for sid in sessions], ["running", "running"])
        chats = [row["pid"] for row in self.noted(timeline, "chat") if row.get("session")]
        (_, server) = host_fakes.calls(self.cfg, "rc-server")
        os.kill(server["pid"], signal.SIGTERM)
        host_fakes.wait_until(lambda: len(self.noted(timeline, "chat-ended")) == 2,
                              message="the server never ended its chats")
        self.check()  # their SessionEnd, read while their server still runs
        self.assertTrue(alive(server["pid"]))
        self.assertEqual([self.state(sid) for sid in sessions], ["running", "running"])  # not decided yet
        resume, seen = self.daemon.sessions.resume_remote, []

        def watched(sid, plan_id):
            seen.append((sid, any(map(alive, chats))))
            return resume(sid, plan_id)
        with mock.patch.object(self.daemon.sessions, "resume_remote", side_effect=watched):
            host_fakes.wait_until(lambda: (self.check(), len(seen) == 2)[1], timeout=30,
                                  message="the chats never came back")
        self.assertEqual(sorted(seen), [("asked", False), ("busy", False)])
        prompts = lambda sid: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                               if c["env"]["RELAY_SESSION"] == sid]
        host_fakes.wait_until(lambda: (self.check(), prompts("busy") == [CONTINUE])[1], timeout=20,
                              message="the cut-off turn never carried on")
        for _ in range(3):
            self.check()
        self.assertEqual(prompts("asked"), [])
        for sid in sessions:
            with self.subTest(sid=sid):
                self.assertEqual(len(self.launches(sid, 1)), 1)
        self.assertEqual(self.host_notices(), [
            "relay: Fix the login screen ended before Claude answered its last prompt, so Relay didn't send it on when "
            "it came back. Send it again if you still want it."])

    def test_a_chat_ended_while_its_server_serves_on_rests_once_its_server_clearly_isnt_stopping(self):   # G1
        # Ended or archived in Claude's apps: its server ends it, and serves on. Until the wait is over, its SessionEnd
        # could be a server's stop, which ends its chats first; once it is, the chat rests, and nothing is said.
        timeline = self.served_chats("archived")
        (chat,) = [row["pid"] for row in self.noted(timeline, "chat") if row.get("session")]
        self.daemon.revive_grace = 1.0
        with mock.patch.object(host_sessions, "ENDED_WAIT", 2.0):
            os.kill(chat, signal.SIGTERM)
            host_fakes.wait_until(lambda: self.noted(timeline, "chat-ended"), message="the chat never ended")
            self.check()
            self.assertEqual(self.state("archived"), "idle")  # its server might be stopping
            time.sleep(2.1)
            self.check()
            self.assertEqual(self.state("archived"), "parked")
            for _ in range(3):  # past the revive grace: it isn't brought back
                time.sleep(0.5)
                self.check()
        self.assertEqual((self.launches("archived"), self.host_notices()), ([], []))
        self.assertTrue(self.daemon.tmux.alive(self.window()))  # its server serves on

    def test_a_move_takes_the_chats_its_stop_ends_once(self):   # G1
        # Relay's own stop of a server ends its chats as any stop does, while their server still runs: the journal
        # carries them, and nothing else brings them back or rests them.
        timeline = self.served_chats("moving")
        spool_chat_hook(self.cfg, "moving", "UserPromptSubmit", prompt="Ship it")
        host_fakes.begin_turn(self.cfg.plan_dir("a") / "projects" / "fake-project" / "moving.jsonl", "Ship it")
        self.check()
        reading, polls = threading.Event(), []

        def daemon_loop():  # the daemon's loop reads the spool while a move from the command line runs
            while not reading.is_set():
                polls.append(self.daemon.ingest.poll())
                time.sleep(0.05)
        loop = threading.Thread(target=daemon_loop)
        with mock.patch.object(host_sessions, "ENDED_WAIT", 1.0):
            loop.start()
            try:
                result = HostApp(self.cfg).transfer.run("b")
            finally:
                reading.set()
                loop.join()
            self.assertEqual((result["phase"], result["moved"]), ("done", ["moving"]))
            self.assertTrue(self.noted(timeline, "chat-ended"))  # its server ended it
            prompts = lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                               if c["env"]["RELAY_SESSION"] == "moving"]
            host_fakes.wait_until(lambda: (self.check(), prompts() == [CONTINUE])[1], timeout=20,
                                  message="the cut-off turn never carried on")
            for _ in range(4):  # past the wait and the revive grace
                time.sleep(0.4)
                self.check()
        (launch,) = self.launches("moving", 1)
        self.assertEqual(launch["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
        row = self.daemon.db.get("sessions", "moving")
        self.assertEqual((row["remote"], row["plan"], row["state"]), ("window", "b", "idle"))
        self.assertEqual(self.host_notices(), ["Moved to Plan B"])

    def remote_on(self, sid):
        """The chat window's Remote Control has come on, as the daemon's watch sees it."""
        host_fakes.wait_until(lambda: (self.daemon.sessions.watch_remote(),
                                       self.daemon.db.get("sessions", sid)["rc_pending"] is None)[1],
                              message=f"{sid}'s Remote Control never came on")

    def test_a_chat_ended_in_claudes_apps_is_parked_and_never_carried(self):   # G3
        # Ended or archived from the phone, a chat window only disconnects: 2.1.332 records why (code 4090), and its
        # program runs on, where a move or a restart would bring the chat back to the phone.
        self.chats()
        self.remote_on("windowed")
        row = self.daemon.db.get("sessions", "windowed")
        host_fakes.end_in_apps(Path(row["transcript"]))
        self.check()
        self.assertFalse(alive(row["pid"]))
        parked = self.daemon.db.get("sessions", "windowed")
        self.assertEqual((parked["state"], parked["pid"], self.daemon.tmux.window("windowed")), ("parked", None, None))
        self.assertEqual(self.host_notices(), [])  # Charles did it himself
        for move in (lambda: self.daemon.transfer.run("b"), lambda: self.daemon.transfer.relaunch(reason="settings")):
            self.assertNotIn("windowed", move()["moved"])
            self.assertEqual(len(self.launches("windowed")), 1)
        # Brought back by hand, its Remote Control connects again after the 4090, and it runs on.
        self.daemon.sessions.resume("windowed")
        self.remote_on("windowed")
        for _ in range(3):
            self.check()
        self.assertEqual((self.state("windowed"), self.daemon.tmux.alive("windowed")), ("idle", True))

    def test_a_chat_window_that_only_shows_or_hits_a_disconnect_runs_on(self):   # G fix round, review I2 and I3
        # Its screen quoting the line, as a chat at work on Relay itself can, says nothing: Claude Code records the real
        # one. Nor does a disconnect Charles didn't cause, as a failure of the connection, which Claude Code offers to
        # reconnect: the chat's at work, and stopping it would lose it with nothing said.
        host_fakes.set_mode(self.cfg, say=host_fakes.DISCONNECTED)  # below its Remote Control's line, and not recorded
        for sid in ("quoting", "reconnecting"):
            spool_chat(self.cfg, sid, self.folder, time.time() - 60)
        self.daemon.ingest.poll()
        for sid in ("quoting", "reconnecting"):
            set_state(self.daemon.db, sid, "parked")
            self.daemon.sessions.resume(sid)
            self.remote_on(sid)
        for said in (host_fakes.WENT_STALE, host_fakes.NOT_ACTIVE_WORKER, host_fakes.MOVED_REGION):
            host_fakes.end_in_apps(Path(self.daemon.db.get("sessions", "reconnecting")["transcript"]), said=said)
        for _ in range(2):
            self.check()
        for sid in ("quoting", "reconnecting"):
            with self.subTest(sid=sid):
                self.assertEqual((self.state(sid), self.daemon.tmux.alive(sid)), ("idle", True))

    def test_a_chat_ended_in_claudes_apps_whose_program_then_ends_isnt_brought_back(self):   # G3
        self.chats()
        self.remote_on("windowed")
        row = self.daemon.db.get("sessions", "windowed")
        host_fakes.end_in_apps(Path(row["transcript"]))
        os.kill(row["pid"], signal.SIGKILL)  # before the daemon's next look
        host_fakes.wait_until(lambda: not alive(row["pid"]))
        self.assertEqual(self.daemon.sessions.reap(), ["windowed"])
        time.sleep(0.5)  # a chat started again would have logged its launch by now
        self.assertEqual((self.state("windowed"), len(self.launches("windowed")), self.host_notices()),
                         ("parked", 1, []))

    def test_a_host_started_twice_after_a_reboot_still_brings_back_a_cut_off_chat(self):
        spool_chat(self.cfg, "cut-off", self.folder, time.time() - 60, ("UserPromptSubmit", {"prompt": "Ship it"}))
        self.daemon.ingest.poll()
        Tmux(socket=self.cfg.socket, binary=self.cfg.tmux_bin).kill_server()  # the mini restarts
        first = HostApp(self.cfg)
        first.revive_grace = 2.0
        first.startup()  # it starts the server again
        second = HostApp(self.cfg)
        second.revive_grace = 2.0
        second.startup()  # and the host starts again before the wait is over, taking the server over
        prompts = lambda: [c["text"] for c in host_fakes.calls(self.cfg, "prompt")
                           if c["env"]["RELAY_SESSION"] == "cut-off"]
        host_fakes.wait_until(lambda: (self.check(second), prompts() == [CONTINUE])[1], timeout=20,
                              message="the cut-off turn never carried on")
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir("a"))] * 2)
        self.assertEqual(len(self.launches("cut-off", 1)), 1)

    def test_a_chat_brought_back_while_the_network_is_down_isnt_stopped_for_it(self):   # E5 (hunt 2A §6)
        self.daemon.sessions.rc_wait = 1.0  # 60 s on the mini
        # The power comes back before the router does: the folder's server can't reach Claude's service, and a
        # chat brought back now turns its Remote Control on only once the network is there, a few seconds later.
        host_fakes.set_mode(self.cfg, rc_never_connects=True, rc_active_after=4.0)
        self.daemon.servers.stop_all()
        self.check()  # the server starts again, and can't connect
        spool_chat(self.cfg, "busy", self.folder, time.time() - 60)
        self.daemon.ingest.poll()
        set_state(self.daemon.db, "busy", "parked")
        self.daemon.sessions.resume("busy")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:  # the daemon's loop, past rc_wait
            self.daemon._last["reap"] = 0.0
            self.check()
            time.sleep(0.1)
        self.assertNotEqual(self.state("busy"), "stopped")
        host_fakes.wait_until(lambda: (self.check(), self.daemon.db.get("sessions", "busy")["rc_pending"])[1] is None,
                              timeout=10, message="its Remote Control never came on")
        self.assertEqual(self.host_notices(), [])

    def host_notices(self):
        return [e["data"]["text"] for e in self.daemon.db.events_after(0, 100000)
                if e["type"] == "notice" and e["session"] is None]

    def test_a_host_start_fails_the_prompts_the_chat_window_left(self):   # E14 (Task 14 review I2)
        typed = time.time() - 3 * 86400
        self.daemon.db.upsert("prompts", {"id": "p-left", "session": "s1", "text": "Delete the staging database",
                                          "status": "queued", "created": typed, "sent": None, "delivered": None})
        with self.assertLogs("relay.host", "WARNING") as logged:
            HostApp(self.cfg).startup()
        self.assertIn("failed 1 prompt(s) the chat window had queued, so none is pasted later",
                      "\n".join(logged.output))
        self.assertEqual(self.daemon.db.get("prompts", "p-left")["status"], "failed")

    def test_a_host_restart_leaves_the_chats_that_still_run(self):
        pids = self.chats()
        HostApp(self.cfg).startup()  # the host restarts, and tmux keeps the server and the windows running
        self.assertEqual(self.starts(), [str(self.cfg.plan_dir("a"))])
        time.sleep(0.5)  # a chat started again would have logged its launch by now
        for sid, state, count in (("served", "running", 0), ("served-old", "idle", 0), ("windowed", "idle", 1),
                                  ("windowed-old", "idle", 1)):
            with self.subTest(sid=sid):
                self.assertEqual((self.state(sid), len(self.launches(sid))), (state, count))
        self.assertTrue(all(alive(pid) for pid in pids.values()))
        self.assertEqual(host_fakes.calls(self.cfg, "prompt"), [])

    def test_a_chat_window_whose_program_dies_comes_back(self):
        pids = self.chats()
        # One is ended from the phone with /exit, which Claude Code reports in SessionEnd before its program goes;
        # the other's program crashes. The reaper reads the spool itself before it decides.
        self.daemon.db.upsert("sessions", {"id": "windowed-old", "last_activity": time.time() - 60})
        host_fakes.spool_hook(self.cfg, "windowed-old", "SessionEnd", reason="prompt_input_exit")
        for pid in pids.values():
            os.kill(pid, signal.SIGKILL)
        host_fakes.wait_until(lambda: not any(alive(pid) for pid in pids.values()))
        self.assertEqual(self.daemon.sessions.reap(), [])
        self.assertEqual(self.launches("windowed", 2)[-1]["argv"][:3], ["--resume", "windowed", "--remote-control"])
        time.sleep(0.5)  # a chat started again would have logged its launch by now
        self.assertEqual((self.state("windowed-old"), len(self.launches("windowed-old"))), ("parked", 1))

    def test_chat_windows_idle_for_three_days_are_closed(self):
        self.chats()
        self.daemon.db.upsert("sessions", {"id": "windowed-old", "last_activity": time.time() - 4 * 86400})
        self.daemon.tick()
        self.assertEqual(self.state("windowed-old"), "idle")  # looked for every ten minutes
        self.daemon._last["refresh"] = time.monotonic() - REFRESH_SECONDS
        self.daemon.tick()
        self.assertEqual([self.state(sid) for sid in ("windowed", "windowed-old")], ["idle", "parked"])


if __name__ == "__main__":
    unittest.main()
