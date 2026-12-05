from datetime import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import stat
import sys
import threading
import time
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import api, usage_probe  # noqa: E402
from Host.api import APIServer  # noqa: E402
from Host.db import session_object  # noqa: E402
from Host.daemon import HostApp  # noqa: E402
from Host.db import set_state  # noqa: E402
from Host.release_check import CheckResult  # noqa: E402
from Host.usage_probe import UsageProbe  # noqa: E402

PLAN_FIELDS = {"id", "label", "priority", "current", "signedIn", "emailMasked", "subscription", "status",
               "loginExpiresAt", "usage"}
EVENT_FIELDS = {"seq", "t", "session", "type", "data"}


class APITests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self, heartbeat=0.3, poll_interval=0.05)
        self.app = HostApp(self.cfg)
        for plan_id in ("a", "b"):
            self.app.plans.add(plan_id, f"Plan {plan_id.upper()}")
            host_fakes.sign_in(self.cfg, plan_id, email=f"{plan_id}{plan_id}@example.com")
        self.app.plans.refresh()
        self.db = self.app.db
        self.token = secrets.token_urlsafe(32)
        self.db.upsert("devices", {"id": "macbook", "name": "MacBook", "created": time.time(),
                                   "token_hash": hashlib.sha256(self.token.encode()).hexdigest()})
        self.server = APIServer(self.app, port=0, heartbeat=0.3, poll=0.05)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.port = self.server.server_address[1]
        self.project = self.cfg.projects_root / "gleam"
        self.project.mkdir(parents=True)

    def request(self, method, path, body=None, token="default", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(conn.close)
        sent = dict(headers or {})
        if token is not None:
            sent["Authorization"] = f"Bearer {self.token if token == 'default' else token}"
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=sent)
        response = conn.getresponse()
        data = response.read()
        return response.status, (json.loads(data) if data else None)

    def stream(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", path, headers={"Authorization": f"Bearer {self.token}", **(headers or {})})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
        return response

    @staticmethod
    def frame(response):
        """The next SSE frame's lines, up to its blank line."""
        lines = []
        while True:
            line = response.readline().decode("utf-8")
            if not line:
                raise EOFError("the stream closed")
            if line in ("\n", "\r\n"):
                if lines:
                    return lines
                continue
            lines.append(line.rstrip("\r\n"))

    def next_event(self, response):
        while True:
            lines = self.frame(response)
            if lines[0].startswith(":"):
                continue
            fields = dict(line.split(": ", 1) for line in lines)
            return int(fields["id"]), fields["event"], json.loads(fields["data"])

    def add_session(self, sid="s1", state="idle"):
        self.db.upsert("sessions", {"id": sid, "plan": "a", "cwd": str(self.project), "state": state,
                                    "created": 1.0, "updated": 1.0})

    def test_folders_are_added_and_removed(self):
        status, body = self.request("POST", "/v1/folders", {"path": str(self.project)})
        self.assertEqual(status, 201)
        self.assertEqual((body["folder"]["name"], body["folder"]["spawn"]), ("gleam", "same-dir"))
        self.assertEqual([f["name"] for f in self.request("GET", "/v1/state")[1]["folders"]], ["gleam"])
        self.assertEqual(self.request("POST", "/v1/folders", {"path": str(self.project)})[0], 409)
        self.assertEqual(self.request("POST", "/v1/folders", {})[0], 400)
        self.assertEqual(self.request("DELETE", "/v1/folders/gleam"), (200, {}))
        self.assertEqual(self.request("GET", "/v1/state")[1]["folders"], [])
        self.assertEqual(self.request("DELETE", "/v1/folders/gleam")[0], 404)

    def test_a_folder_is_served_when_added_and_stopped_when_removed(self):
        self.app.servers.start_all("a")
        self.addCleanup(self.app.servers.stop_all)
        self.request("POST", "/v1/folders", {"path": str(self.project)})
        window = self.app.servers.window(self.app.folders.get("gleam"))
        self.assertIn(window, self.app.tmux.windows())
        self.request("DELETE", "/v1/folders/gleam")
        self.assertNotIn(window, self.app.tmux.windows())

    def test_a_folder_whose_name_has_a_space_an_accent_or_a_plus_is_removed_by_that_name(self):
        self.app.servers.start_all("a")
        self.addCleanup(self.app.servers.stop_all)
        # Each name as Relay for Mac sends it (Foundation's URL.append(component:)), and one encoded as Python does.
        paths = {"My App": "/v1/folders/My%20App", "café": "/v1/folders/caf%C3%A9", "a+b": "/v1/folders/a+b",
                 "c+d": "/v1/folders/c%2Bd"}
        for name in paths:
            (self.cfg.projects_root / name).mkdir()
            status, body = self.request("POST", "/v1/folders", {"path": str(self.cfg.projects_root / name)})
            self.assertEqual((status, body["folder"]["name"]), (201, name))
        self.assertEqual(len([w for w in self.app.tmux.windows() if w.startswith("rc-")]), 4)
        for name, path in paths.items():
            with self.subTest(name=name):
                self.assertEqual(self.request("DELETE", path), (200, {}))
        self.assertEqual(self.request("GET", "/v1/state")[1]["folders"], [])
        self.assertEqual([w for w in self.app.tmux.windows() if w.startswith("rc-")], [])
        self.assertEqual(self.request("DELETE", "/v1/folders/My%20App")[0], 404)

    def test_a_removed_folders_chats_rest_for_resume_by_hand(self):
        self.app.servers.start_all("a")
        self.addCleanup(self.app.servers.stop_all)
        nested = self.project / "app"  # served on its own, inside the folder
        nested.mkdir()
        for folder in (self.project, nested):
            self.request("POST", "/v1/folders", {"path": str(folder)})
        busy = "7f3c9a1e-busy-in-gleam"
        for sid, cwd in (("in-gleam", self.project), ("in-app", nested), (busy, self.project)):  # adopted by hooks
            record = {"t": time.time(), "event": "SessionStart", "relay": None, "config": str(self.cfg.plan_dir("a")),
                      "data": {"session_id": sid, "cwd": str(cwd), "source": "startup"}}
            (self.cfg.spool / f"{sid}.jsonl").write_text(json.dumps(record) + "\n")
        asked = {"t": time.time(), "event": "UserPromptSubmit", "relay": None, "config": str(self.cfg.plan_dir("a")),
                 "data": {"session_id": busy, "prompt": "Ship the coupon fix", "hook_event_name": "UserPromptSubmit"}}
        with open(self.cfg.spool / f"{busy}.jsonl", "a") as stream:  # its turn under way
            stream.write(json.dumps(asked) + "\n")
        self.app.ingest.poll()
        self.assertEqual(self.request("DELETE", "/v1/folders/gleam"), (200, {}))
        # Its chats ended with its server: they rest, so Resume can bring them back. The inner folder's runs on.
        self.assertEqual([self.db.get("sessions", sid)["state"] for sid in ("in-gleam", "in-app", busy)],
                         ["parked", "idle", "stopped"])
        # The one cut off mid-turn waits for Charles, who's told why it stopped (final review, Minor 5).
        notices = [e["data"] for e in self.db.events_after(0, 100000) if e["type"] == "notice"]
        self.assertEqual(notices, [{"level": "warn", "chat": busy, "text": (
            "gleam: Ship the coupon fix stopped mid-turn because its folder was removed from Relay. Bring it back on "
            "the mini with: python3 -m Host resume 7f3c9a1e")}])

    def test_a_move_cut_short_on_its_thread_is_left_to_the_daemons_next_check(self):   # final review, Minor 5
        tid = self.app.transfer.begin("b")["id"]
        with mock.patch.object(self.app.transfer, "finish", side_effect=RuntimeError("cut short")), \
                self.assertLogs("relay.host", "ERROR") as logged:
            api._finish_transfer(self.app, tid)
        self.assertIn(f"transfer {tid} stopped partway; Relay Host's next check of its servers finishes its journal",
                      logged.output[0])

    def test_each_check_carries_on_the_chat_windows_a_usage_limit_stopped(self):
        with mock.patch.object(self.app.sessions, "continue_after_limits", return_value=[]) as carried:
            self.app._last["check"] = float("-inf")  # a check is due
            self.app.tick()
            self.app.tick()  # the next check's, not this one's
        carried.assert_called_once_with()

    def test_servers_start_once_the_first_plan_appears(self):
        cfg = host_fakes.make_host(self)
        app = HostApp(cfg)
        self.addCleanup(app.servers.stop_all)
        folder = cfg.projects_root / "gleam"
        folder.mkdir(parents=True)
        app.folders.add(str(folder))
        app.startup()
        app.tick()
        self.assertEqual(host_fakes.calls(cfg, "rc-start"), [])
        app.plans.add("a", "Plan A")
        host_fakes.sign_in(cfg, "a")
        app._last["check"] = 0.0
        app.tick()
        self.assertIn(app.servers.window(app.folders.get("gleam")), app.tmux.windows())
        self.assertEqual(app.servers.states()[0]["state"], "starting")

    def test_a_check_during_removal_cannot_bring_the_server_back(self):
        self.app.servers.start_all("a")
        self.addCleanup(self.app.servers.stop_all)
        self.request("POST", "/v1/folders", {"path": str(self.project)})
        window = self.app.servers.window(self.app.folders.get("gleam"))
        finish, threads = self.app.servers._finish, []

        def finish_then_check(*args):
            done = finish(*args)
            thread = threading.Thread(target=self.app.servers.check)
            thread.start()
            thread.join(0.5)  # a daemon check landing between the stop and the row's removal
            threads.append(thread)
            return done

        with mock.patch.object(self.app.servers, "_finish", finish_then_check):
            self.assertEqual(self.request("DELETE", "/v1/folders/gleam"), (200, {}))
        for thread in threads:
            thread.join()
        self.assertNotIn(window, self.app.tmux.windows())

    def test_state_lists_the_chats_whose_program_runs(self):
        for sid, state in (("s-starting", "starting"), ("s-idle", "idle"), ("s-running", "running"),
                           ("s-needs", "needs_you"), ("s-error", "error"), ("s-parked", "parked"),
                           ("s-stopped", "stopped")):
            self.add_session(sid, state)
        self.db.upsert("sessions", {"id": "s-idle", "title": "Fix the lesson list"})
        self.db.upsert("sessions", {"id": "s-archived", "plan": "a", "cwd": str(self.project), "state": "idle",
                                    "created": 1.0, "updated": 1.0, "archived": 1})
        status, state = self.request("GET", "/v1/state")
        self.assertEqual(status, 200)
        by_id = {s["id"]: s for s in state["sessions"]}
        self.assertEqual(set(by_id), {"s-starting", "s-idle", "s-running", "s-needs", "s-error"})
        self.assertEqual(by_id["s-idle"], session_object(self.db.get("sessions", "s-idle")))
        self.assertEqual((by_id["s-idle"]["title"], by_id["s-idle"]["project"], by_id["s-idle"]["state"]),
                         ("Fix the lesson list", "gleam", "idle"))

    def test_state_needs_a_token(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for token in (None, "wrong", ""):
            with self.subTest(token=token):
                self.assertEqual(self.request("GET", "/v1/state", token=token), (401, {"error": "unauthorized"}))
        self.assertEqual(self.request("POST", "/v1/transfer", {"plan": "b"}, token=None)[0], 401)
        self.assertEqual(self.request("GET", "/v1/events", token="wrong")[0], 401)
        self.add_session()
        status, state = self.request("GET", "/v1/state")
        self.assertEqual(status, 200)
        # What the panel draws: Claude's own apps keep the list of chats, so only those that run are here, for their
        # titles and states (a chat that finishes notifies).
        self.assertEqual(set(state), {"plans", "folders", "lastSeq", "host", "claude", "notices", "transfer",
                                      "settings", "sessions"})
        self.assertEqual((state["folders"], state["notices"], state["transfer"]), ([], [], None))
        # Nothing pinned or looked for yet: the host hasn't started.
        self.assertEqual(state["claude"], {"version": None, "candidate": None, "checkedAt": None, "result": None,
                                           "step": None, "detail": None})
        self.assertEqual([set(p) for p in state["plans"]], [PLAN_FIELDS, PLAN_FIELDS])
        a = state["plans"][0]
        self.assertEqual((a["id"], a["current"], a["signedIn"], a["emailMasked"], a["status"], a["usage"]),
                         ("a", True, True, "aa•••@example.com", "ok", None))
        self.assertEqual(state["lastSeq"], self.db.last_seq())
        self.assertEqual(state["host"]["version"], "1")
        self.assertIn("claudeVersion", state["host"])
        self.assertEqual(self.request("GET", "/v1/nope")[0], 404)
        self.assertIsNotNone(self.db.get("devices", "macbook")["last_seen"])

    def test_a_plans_usage_carries_each_models_week_as_its_usage_screen_read_it(self):
        # The client plan's /usage on the mini at 6:20am on 29 November: its session, its week for all models, and Fable's
        # week of its own.
        screen = ("  Current session\n  0% used\n\n  Current week (all models)\n  ████ 96% used\n"
                  "  Resets Nov 29 at 3:59pm (America/New_York)\n\n  Current week (Fable)\n  █ 12% used\n"
                  "  Resets Nov 29 at 3:59pm (America/New_York)\n")
        new_york = ZoneInfo("America/New_York")
        read = datetime(2026, 11, 29, 6, 20, tzinfo=new_york).timestamp()
        week = datetime(2026, 11, 29, 15, 59, tzinfo=new_york).timestamp()
        stream = self.stream("/v1/events")
        probe = UsageProbe(self.db, self.cfg, None, None)
        probe._store("b", usage_probe.parse_usage(screen, read), read)
        five, seven = {"usedPercentage": 0.0, "resetsAt": None}, {"usedPercentage": 96.0, "resetsAt": week}
        usage = {"fiveHour": five, "sevenDay": seven, "models": {"Fable": {"usedPercentage": 12.0, "resetsAt": week}},
                 "observedAt": read, "screen": {"fiveHour": five, "sevenDay": seven, "observedAt": read}}
        b = self.request("GET", "/v1/state")[1]["plans"][1]
        self.assertEqual((b["id"], b["status"], b["usage"]), ("b", "ok", usage))
        self.assertEqual(self.next_event(stream)[2]["data"], {"plan": "b", "usage": usage})

    def test_the_chat_windows_routes_are_gone_and_the_panels_still_answer(self):
        # Claude's own apps hold the conversations now: the routes only Relay for Mac's chat window called are gone.
        self.add_session()
        for method, path, body in (("GET", "/v1/sessions/s1/timeline", None),
                                   ("POST", "/v1/sessions", {"cwd": str(self.project)}),
                                   ("POST", "/v1/sessions/s1/prompts", {"id": "p1", "text": "hello"}),
                                   ("POST", "/v1/sessions/s1/interrupt", {}),
                                   ("POST", "/v1/sessions/s1/resume", {}),
                                   ("GET", "/v1/sessions/s1/terminal", None),
                                   ("POST", "/v1/requests/s1-toolu_q", {"answers": ["Red"]})):
            with self.subTest(route=f"{method} {path}"):
                self.assertEqual(self.request(method, path, body), (404, {"error": "There's no such route."}))
        self.assertEqual((self.db.rows("prompts"), self.db.get("sessions", "s1")["state"]), ([], "idle"))
        # Every route the panel calls still answers.
        self.assertEqual(self.request("GET", "/v1/state")[0], 200)
        self.stream("/v1/events")
        self.assertEqual(self.request("GET", "/v1/projects")[0], 200)
        self.assertEqual(self.request("GET", "/v1/doctor")[0], 200)
        self.assertEqual(self.request("POST", "/v1/folders", {"path": str(self.project)})[0], 201)
        self.assertEqual(self.request("DELETE", "/v1/folders/gleam"), (200, {}))
        self.assertEqual(self.request("POST", "/v1/transfer", {"plan": "a"}),
                         (409, {"error": "Plan A is already the current plan."}))
        self.assertEqual(self.request("POST", "/v1/plans/a/code", {})[0], 400)  # the code it needs, not a 404
        self.assertEqual(self.request("POST", "/v1/plans", {"id": "../x", "label": "bad"})[0], 400)

    def test_state_says_which_claude_code_relay_uses_and_how_its_last_look_went(self):
        self.app.updater.fetch = host_fakes.ReleaseServer(self.cfg, "2.1.340")
        self.app.updater.check = host_fakes.FakeCheck(CheckResult(False, "chat", "The chat didn't reply within 60 "
                                                                                   "seconds."))
        self.cfg.claude_bin = str(host_fakes.install_claude(self.cfg, "2.1.332"))
        self.app.updater.adopt()
        response = self.stream(f"/v1/events?after={self.db.last_seq()}")
        self.app.updater.tick(1764020000.0)
        claude = {"version": "2.1.332", "candidate": "2.1.340", "checkedAt": 1764020000.0, "result": "failed",
                  "step": "chat", "detail": "The chat didn't reply within 60 seconds."}
        self.assertEqual(self.request("GET", "/v1/state")[1]["claude"], claude)
        _, kind, event = self.next_event(response)
        self.assertEqual((kind, event["session"], event["data"]), ("claude.status", None, {"claude": claude}))

    def test_a_chat_that_waits_for_charles_is_in_the_state_until_it_runs_again_or_he_dismisses_it(self):
        for sid in ("7f3c9a1e-stopped", "2a9d4e7b-held"):
            self.add_session(sid, state="stopped")
            self.app.sessions._wait_for_charles(sid, f"Claude Code stopped mid-turn in gleam. Bring it back on the "
                                                     f"mini with: python3 -m Host resume {sid[:8]}")
        self.db.add_event(None, "notice", {"text": "Moved to Plan B", "level": "info"})  # said once, as it happens
        notices = self.request("GET", "/v1/state")[1]["notices"]
        self.assertEqual([(set(n), n["type"], n["session"], n["data"]["level"], n["data"]["chat"]) for n in notices],
                         [(EVENT_FIELDS, "notice", None, "warn", "7f3c9a1e-stopped"),
                          (EVENT_FIELDS, "notice", None, "warn", "2a9d4e7b-held")])
        self.assertEqual(notices[0]["data"]["text"], "Claude Code stopped mid-turn in gleam. Bring it back on the mini "
                                                     "with: python3 -m Host resume 7f3c9a1e")
        # Charles dismisses one, on any screen: no screen is shown it again.
        self.assertEqual(self.request("DELETE", f"/v1/notices/{notices[1]['seq']}"), (200, {}))
        self.assertEqual(self.request("DELETE", f"/v1/notices/{notices[1]['seq']}")[0], 404)
        self.assertEqual([n["seq"] for n in self.request("GET", "/v1/state")[1]["notices"]], [notices[0]["seq"]])
        # The other runs again: it no longer waits.
        set_state(self.db, "7f3c9a1e-stopped", "starting")
        self.assertEqual(self.request("GET", "/v1/state")[1]["notices"], [])
        # Every other warning of the last day is kept for a screen that connects later too, until it's dismissed.
        seq = self.db.add_event(None, "notice", {"level": "warn", "text": "Relay restarted gleam before Claude "
                                                 "answered its last prompt, so it didn't send it on."})
        self.assertEqual([n["seq"] for n in self.request("GET", "/v1/state")[1]["notices"]], [seq])
        self.assertEqual(self.request("DELETE", f"/v1/notices/{seq}"), (200, {}))
        self.assertEqual(self.request("GET", "/v1/state")[1]["notices"], [])

    def start_host(self, app=None):
        """Relay Host starting, as its LaunchAgent starts it, with no folder to serve."""
        self.db.set_setting("folders_seeded", True)
        (app or HostApp(self.cfg)).startup(refresh=False)

    def test_a_screen_on_the_mini_connects_with_the_token_relay_host_keeps_for_it(self):
        with self.assertLogs("relay.host", "INFO") as logged:
            self.start_host(self.app)
        path = self.cfg.host / "local-token"
        token = path.read_text()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        device = self.db.get("devices", "local")
        self.assertEqual((device["name"], device["token_hash"]),
                         ("This Mac", hashlib.sha256(token.encode()).hexdigest()))
        status, state = self.request("GET", "/v1/state", token=token)
        self.assertEqual(status, 200)
        # The file alone holds it: no response, line of the log or store does.
        self.assertNotIn(token, json.dumps(state))
        self.assertEqual([line for line in logged.output if token in line], [])
        self.db.close()
        self.assertNotIn(token.encode(), b"".join(p.read_bytes() for p in self.cfg.host.glob("host.db*")))
        self.assertEqual(sorted(p.name for p in self.cfg.host.iterdir() if "local-token" in p.name), ["local-token"])

    def test_a_token_file_kept_across_a_restart_is_made_private_again(self):   # wave H review, Minor 1
        # Restored from a backup, say, readable by every user: the host keeps its token, so an app on the mini stays
        # connected, and the file is Charles's alone again.
        self.start_host(self.app)
        path = self.cfg.host / "local-token"
        token = path.read_text()
        path.chmod(0o644)
        self.start_host()
        self.assertEqual((path.read_text(), stat.S_IMODE(path.stat().st_mode)), (token, 0o600))
        self.assertEqual(self.request("GET", "/v1/state", token=token)[0], 200)

    def test_this_macs_token_survives_a_restart_and_a_lost_one_is_made_anew(self):
        self.start_host(self.app)
        path = self.cfg.host / "local-token"
        token = path.read_text()
        self.start_host()  # the host starts again: an app on the mini keeps its token
        self.assertEqual(path.read_text(), token)
        self.assertEqual(self.request("GET", "/v1/state", token=token)[0], 200)
        # A token file deleted gets a new token, and the old one stops working.
        path.unlink()
        self.start_host()
        fresh = path.read_text()
        self.assertNotEqual(fresh, token)
        self.assertEqual((self.request("GET", "/v1/state", token=token)[0],
                          self.request("GET", "/v1/state", token=fresh)[0]), (401, 200))
        # So does a device that's gone from the store.
        self.db.delete("devices", "local")
        self.start_host()
        self.assertNotEqual(path.read_text(), fresh)
        self.assertEqual((self.request("GET", "/v1/state", token=fresh)[0],
                          self.request("GET", "/v1/state", token=path.read_text())[0]), (401, 200))
        # And a file whose token isn't the device's, as a start cut short between the two could leave.
        path.write_text("not-the-token")
        self.start_host()
        self.assertNotEqual(path.read_text(), "not-the-token")
        self.assertEqual(self.request("GET", "/v1/state", token=path.read_text())[0], 200)
        self.assertEqual([d["id"] for d in self.db.rows("devices", order="id")], ["local", "macbook"])

    def test_a_notice_dismissed_on_one_screen_leaves_every_other(self):
        seq = self.db.notice("Relay restarted gleam before Claude answered its last prompt, so it didn't send it on.")
        other = self.stream(f"/v1/events?after={seq}")  # another screen, showing it
        self.assertEqual(self.request("DELETE", f"/v1/notices/{seq}"), (200, {}))
        self.db.notice("Moved to Plan B", "info")  # whatever comes next
        _, kind, event = self.next_event(other)
        self.assertEqual((kind, event["session"], event["data"]), ("notice.dismissed", None, {"seq": seq}))
        # Once only, and never for a notice that's gone already or never was.
        last = self.db.last_seq()
        self.assertEqual(self.request("DELETE", f"/v1/notices/{seq}")[0], 404)
        self.assertEqual(self.request("DELETE", f"/v1/notices/{seq + 1000}")[0], 404)
        self.assertEqual(self.db.last_seq(), last)
        dismissed = [e["data"] for e in self.db.events_after(0, 100000) if e["type"] == "notice.dismissed"]
        self.assertEqual(dismissed, [{"seq": seq}])
        # The event and the dismissal are one write: a screen is never told of one the host didn't keep.
        kept = self.db.notice("Relay couldn't close gleam's window.")
        with mock.patch.object(self.db, "add_event", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.OperationalError):
                self.app.sessions.dismiss(kept)
        self.assertEqual([n["seq"] for n in self.request("GET", "/v1/state")[1]["notices"]], [kept])

    def test_restart_now_tells_the_daemon_to_go_over_the_work_under_way(self):   # 2026-12-03
        # The warning that asks carries its button, and the route notes Charles's answer, to that question, for the
        # daemon's next check. With no question out, nothing is noted.
        self.assertEqual(self.request("POST", "/v1/restart", {}), (202, {}))
        self.assertIsNone(self.db.setting("restart_go"))
        seq = self.db.notice("Claude Code 2.1.340 is ready…", action="restart")
        self.db.set_setting("restart_asked", {"seq": seq, "key": "2.1.340"})
        self.assertEqual(self.request("GET", "/v1/state")[1]["notices"][-1]["data"]["action"], "restart")
        self.assertEqual(self.request("POST", "/v1/restart", {}), (202, {}))
        self.assertEqual(self.db.setting("restart_go")["key"], "2.1.340")
        self.assertEqual(self.request("DELETE", f"/v1/notices/{seq}")[0], 200)

    def test_a_plan_is_signed_in_again_as_itself(self):   # E7 (hunt 2B I5, probe_signin)
        status, body = self.request("POST", "/v1/plans", {"label": "work"})
        made = body["plan"]["id"]
        self.assertEqual((status, made), (201, "c"))
        self.assertEqual(self.request("POST", f"/v1/plans/{made}/code", {"code": "a-mistyped-code"})[0], 200)
        # The code was wrong, so Claude Code's sign-in ended: the host says how to get a new link.
        self.assertEqual(self.request("POST", f"/v1/plans/{made}/code", {"code": "good-code"}),
                         (409, {"error": "This sign-in has ended. For a new link, choose Sign in again… on the plan in "
                                         "Relay for Mac, or run on the mini: python3 -m Host plans login c"}))
        # Sign in again… posts the plan's own ID: the same plan, with a new link, and no other.
        status, body = self.request("POST", "/v1/plans", {"id": made, "label": "work"})
        self.assertEqual((status, body["plan"]["id"], body["plan"]["label"]), (201, "c", "work"))
        self.assertTrue(body["signin"]["url"].startswith("https://claude.ai/oauth/authorize"))
        status, body = self.request("POST", f"/v1/plans/{made}/code", {"code": "good-code"})
        self.assertEqual((status, body["plan"]["signedIn"]), (200, True))
        self.assertEqual([p["id"] for p in self.request("GET", "/v1/state")[1]["plans"]], ["a", "b", "c"])

    def test_an_account_is_renamed_and_every_screen_hears_of_it(self):
        before = self.db.last_seq()
        signin = self.db.get("plans", "a")["auth"]
        status, body = self.request("PATCH", "/v1/plans/a", {"label": "  Work  "})
        self.assertEqual((status, set(body)), (200, {"plan"}))
        self.assertEqual((body["plan"]["id"], body["plan"]["label"]), ("a", "Work"))
        events = [e for e in self.db.events_after(before, 100) if e["type"] == "plan.status"]
        self.assertEqual([e["data"] for e in events], [{"plan": body["plan"]}])
        # Nothing else changes: the plan's place, the current plan, its folder and its sign-in.
        state = self.request("GET", "/v1/state")[1]
        self.assertEqual([(p["id"], p["label"], p["current"], p["signedIn"]) for p in state["plans"]],
                         [("a", "Work", True, True), ("b", "Plan B", False, True)])
        self.assertEqual(self.db.get("plans", "a")["config"], str(self.cfg.plan_dir("a")))
        self.assertEqual(self.db.get("plans", "a")["auth"], signin)

    def test_an_accounts_name_must_be_one_to_forty_characters(self):
        before = self.db.last_seq()
        for body in ({"label": ""}, {"label": "   "}, {"label": None}, {}):
            self.assertEqual(self.request("PATCH", "/v1/plans/a", body), (400, {"error": "Give the account a name."}))
        self.assertEqual(self.request("PATCH", "/v1/plans/a", {"label": 7}), (400, {"error": "Give the account a name."}))
        self.assertEqual(self.request("PATCH", "/v1/plans/a", {"label": "x" * 41}),
                         (400, {"error": "A name can be up to 40 characters."}))
        self.assertEqual(self.request("PATCH", "/v1/plans/a", {"label": " " + "x" * 40 + " "})[0], 200)
        self.assertEqual(self.db.get("plans", "a")["label"], "x" * 40)
        self.assertEqual([e["type"] for e in self.db.events_after(before, 100)], ["plan.status"])  # only the good one

    def test_an_account_cannot_take_another_accounts_name_but_can_change_the_case_of_its_own(self):
        before = self.db.last_seq()
        self.assertEqual(self.request("PATCH", "/v1/plans/a", {"label": " plan b "}),
                         (409, {"error": "Another account is already called plan b."}))
        self.assertEqual(self.db.get("plans", "a")["label"], "Plan A")
        self.assertEqual(self.db.events_after(before, 100), [])
        for label in ("PLAN A", "Plan A", "plan a "):
            status, body = self.request("PATCH", "/v1/plans/a", {"label": label})
            self.assertEqual((status, body["plan"]["label"]), (200, label.strip()))

    def test_renaming_an_unknown_account_is_a_404(self):
        status, body = self.request("PATCH", "/v1/plans/zz", {"label": "Work"})
        self.assertEqual(status, 404)
        self.assertEqual(self.request("PATCH", "/v1/plans/zz", {"label": ""})[0], 404)  # unknown before the name is read

    def test_a_screen_that_connects_mid_move_is_told_of_it(self):   # E9 (hunt 2B m2)
        started = self.app.transfer.begin("b")  # from the command line, say, which hasn't finished it yet
        self.assertEqual(self.request("GET", "/v1/state")[1]["transfer"],
                         {"id": started["id"], "target": "b", "phase": "started", "reason": "button",
                          "relaunch": False})
        self.app.transfer.finish(started["id"])
        self.assertIsNone(self.request("GET", "/v1/state")[1]["transfer"])

    def test_events_resume_after_last_event_id(self):
        seqs = [self.db.add_event("s1", "notice", {"text": f"n{i}", "level": "info"}) for i in range(5)]
        response = self.stream("/v1/events", {"Last-Event-ID": str(seqs[1])})
        got = [self.next_event(response) for _ in range(3)]
        self.assertEqual([(seq, kind) for seq, kind, _ in got], [(s, "notice") for s in seqs[2:]])
        seq, kind, event = got[0]
        self.assertEqual(set(event), EVENT_FIELDS)
        self.assertEqual((event["seq"], event["session"], event["type"], event["data"]),
                         (seqs[2], "s1", "notice", {"text": "n2", "level": "info"}))
        # Nothing comes twice: the next thing on the stream is a heartbeat, then only new events.
        self.assertEqual(self.frame(response), [": ping"])
        later = self.db.add_event(None, "notice", {"text": "later", "level": "info"})
        self.assertEqual(self.next_event(response)[0], later)
        # ?after= works the same.
        response = self.stream(f"/v1/events?after={seqs[3]}")
        self.assertEqual([self.next_event(response)[0] for _ in range(2)], [seqs[4], later])

    def test_the_stream_says_ready_before_any_event_or_heartbeat(self):
        # URLSession hands a stream to the app only once body bytes arrive, so a quiet host would look like it
        # was still connecting until its first heartbeat.
        quiet = APIServer(self.app, port=0, heartbeat=60, poll=0.05)
        quiet.start()
        self.addCleanup(quiet.stop)
        conn = http.client.HTTPConnection("127.0.0.1", quiet.server_address[1], timeout=2)
        self.addCleanup(conn.close)
        conn.request("GET", "/v1/events", headers={"Authorization": f"Bearer {self.token}"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        try:
            first = self.frame(response)
        except socket.timeout:
            self.fail("nothing arrived on the stream before its first heartbeat")
        self.assertEqual(first, [": ready"])

    def test_sse_sends_new_events_live(self):
        self.app.servers.start_all("a")
        self.addCleanup(self.app.servers.stop_all)
        response = self.stream(f"/v1/events?after={self.db.last_seq()}")
        self.request("POST", "/v1/folders", {"path": str(self.project)})  # its server starts
        seq, kind, event = self.next_event(response)
        self.assertEqual((kind, event["session"], event["data"]["folder"]["name"]), ("folder.state", None, "gleam"))
        self.assertEqual(seq, event["seq"])
        # Without a cursor, the stream starts with what happens next.
        fresh = self.stream("/v1/events")
        newer = self.db.add_event(None, "notice", {"text": "live", "level": "info"})
        self.assertEqual(self.next_event(fresh)[0], newer)

    def test_a_body_that_isnt_json_is_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/v1/folders", body=b"{not json",
                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual((response.status, json.loads(response.read())), (400, {"error": "The body isn't valid JSON."}))
        self.assertEqual(self.request("GET", "/v1/state")[1]["folders"], [])

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_transfer_post_runs_a_transfer(self):
        sid = host_fakes.chat_window(self.app.sessions, self.project)
        host_fakes.wait_until(lambda: self.app.tick() or self.db.get("sessions", sid)["state"] == "idle")
        self.assertEqual(self.request("POST", "/v1/transfer", {"plan": "a"})[0], 409)  # already current
        self.assertEqual(self.request("POST", "/v1/transfer", {"plan": "zz"})[0], 404)
        status, body = self.request("POST", "/v1/transfer", {"plan": "b"})
        self.assertEqual(status, 202)
        transfer = body["transfer"]
        self.assertEqual((transfer["target"], transfer["phase"]), ("b", "started"))
        host_fakes.wait_until(lambda: (self.db.get("transfers", transfer["id"]) or {}).get("finished"), timeout=20)
        self.assertEqual(self.db.get("transfers", transfer["id"])["phase"], "done")
        status, state = self.request("GET", "/v1/state")
        self.assertEqual([p["id"] for p in state["plans"] if p["current"]], ["b"])
        self.assertEqual(self.db.get("sessions", sid)["plan"], "b")
        kinds = [(e["type"], e["data"].get("phase")) for e in self.db.events_after(0, 10000)
                 if e["type"] in ("transfer", "session.moved")]
        self.assertEqual(kinds, [("transfer", "started"), ("session.moved", None), ("transfer", "done")])

    def test_projects_settings_and_doctor(self):
        (self.cfg.projects_root / "relay").mkdir()
        (self.cfg.projects_root / ".hidden").mkdir()
        (self.cfg.projects_root / "notes.txt").write_text("")
        self.assertEqual(self.request("GET", "/v1/projects"), (200, {
            "root": str(self.cfg.projects_root), "parent": str(self.cfg.projects_root.parent),
            "projects": [{"name": "gleam", "path": str(self.project)},
                         {"name": "relay", "path": str(self.cfg.projects_root / "relay")}]}))
        # The automatic move at a usage limit was removed on request, and its setting with it.
        self.assertEqual(self.request("POST", "/v1/settings", {"autoTransfer": False}),
                         (400, {"error": "Relay has no setting autoTransfer."}))
        status, doctor = self.request("GET", "/v1/doctor")
        self.assertEqual(status, 200)
        names = {c["name"]: c for c in doctor["checks"]}
        self.assertEqual(set(names["Plan a signed in"]), {"name", "ok", "detail"})
        self.assertTrue(names["Plan a signed in"]["ok"])

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_adding_a_plan_starts_its_signin(self):
        # The mini picks the ID: a and b are taken, so the new plan is c.
        status, body = self.request("POST", "/v1/plans", {"label": "work"})
        self.assertEqual(status, 201)
        self.assertEqual(set(body), {"plan", "signin"})
        self.assertEqual(set(body["plan"]), PLAN_FIELDS)
        self.assertEqual((body["plan"]["id"], body["plan"]["label"], body["plan"]["signedIn"]), ("c", "work", False))
        self.assertEqual(body["signin"], {"url": "https://claude.ai/oauth/authorize?code=true&client_id=fake&state=c"})
        status, body = self.request("POST", "/v1/plans/c/code", {"code": "good-code"})
        self.assertEqual(status, 200)
        self.assertEqual((body["plan"]["signedIn"], body["plan"]["status"]), (True, "ok"))
        # Signed in, the login window closes: its screen still shows the pasted code.
        self.assertIsNone(self.app.plans.tmux.window("login-c"))
        self.assertEqual(self.request("POST", "/v1/plans", {"id": "../x", "label": "bad"})[0], 400)


if __name__ == "__main__":
    unittest.main()
