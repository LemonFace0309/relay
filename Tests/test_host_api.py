import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Contracts.recorder import permission_output  # noqa: E402
from Host.api import APIServer  # noqa: E402
from Host.daemon import HostApp  # noqa: E402
from Host.db import set_state  # noqa: E402
from Host.release_check import CheckResult  # noqa: E402

PLAN_FIELDS = {"id", "label", "priority", "current", "signedIn", "emailMasked", "subscription", "status",
               "loginExpiresAt", "usage"}
SESSION_FIELDS = {"id", "plan", "cwd", "project", "title", "state", "created", "updated", "model", "permissionMode",
                  "scheduledTask", "archived"}
REQUEST_FIELDS = {"id", "session", "kind", "tool", "input", "status", "opened"}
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
        for sid, cwd in (("in-gleam", self.project), ("in-app", nested)):  # each adopted from its server's hooks
            record = {"t": time.time(), "event": "SessionStart", "relay": None, "config": str(self.cfg.plan_dir("a")),
                      "data": {"session_id": sid, "cwd": str(cwd), "source": "startup"}}
            (self.cfg.spool / f"{sid}.jsonl").write_text(json.dumps(record) + "\n")
        self.app.ingest.poll()
        self.assertEqual(self.request("DELETE", "/v1/folders/gleam"), (200, {}))
        # Its chat ended with its server: it rests, so Resume can bring it back. The inner folder's runs on.
        self.assertEqual((self.db.get("sessions", "in-gleam")["state"], self.db.get("sessions", "in-app")["state"]),
                         ("parked", "idle"))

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
        self.assertEqual(set(state), {"plans", "sessions", "requests", "folders", "lastSeq", "host", "claude",
                                      "notices"})
        self.assertEqual((state["folders"], state["notices"]), ([], []))
        # Nothing pinned or looked for yet: the host hasn't started.
        self.assertEqual(state["claude"], {"version": None, "candidate": None, "checkedAt": None, "result": None,
                                           "step": None, "detail": None})
        self.assertEqual([set(p) for p in state["plans"]], [PLAN_FIELDS, PLAN_FIELDS])
        a = state["plans"][0]
        self.assertEqual((a["id"], a["current"], a["signedIn"], a["emailMasked"], a["status"], a["usage"]),
                         ("a", True, True, "aa•••@example.com", "ok", None))
        self.assertEqual([set(s) for s in state["sessions"]], [SESSION_FIELDS])
        self.assertEqual(state["sessions"][0]["project"], "gleam")
        self.assertEqual(state["requests"], [])
        self.assertEqual(state["lastSeq"], self.db.last_seq())
        self.assertEqual(state["host"]["version"], "1")
        self.assertIn("claudeVersion", state["host"])
        self.assertEqual(self.request("GET", "/v1/nope")[0], 404)
        self.assertIsNotNone(self.db.get("devices", "macbook")["last_seen"])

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
        self.add_session()
        response = self.stream(f"/v1/events?after={self.db.last_seq()}")
        self.request("POST", "/v1/sessions/s1/prompts", {"id": "p1", "text": "hello"})
        seq, kind, event = self.next_event(response)
        self.assertEqual((kind, event["session"], event["data"]), ("prompt.status", "s1",
                                                                  {"id": "p1", "status": "queued"}))
        self.assertEqual(seq, event["seq"])
        # Without a cursor, the stream starts with what happens next.
        fresh = self.stream("/v1/events")
        newer = self.db.add_event(None, "notice", {"text": "live", "level": "info"})
        self.assertEqual(self.next_event(fresh)[0], newer)

    def test_prompt_post_is_idempotent(self):
        self.add_session()
        first = self.request("POST", "/v1/sessions/s1/prompts", {"id": "p1", "text": "Fix the lesson list"})
        self.assertEqual(first, (202, {"id": "p1", "status": "queued"}))
        self.assertEqual(self.request("POST", "/v1/sessions/s1/prompts", {"id": "p1", "text": "Fix the lesson list"}),
                         first)
        self.assertEqual(len(self.db.rows("prompts")), 1)
        queued = [e for e in self.db.events_after(0, 1000) if e["type"] == "prompt.status"]
        self.assertEqual(len(queued), 1)
        self.db.upsert("prompts", {"id": "p1", "status": "delivered"})
        self.assertEqual(self.request("POST", "/v1/sessions/s1/prompts", {"id": "p1", "text": "Fix the lesson list"}),
                         (202, {"id": "p1", "status": "delivered"}))
        self.assertEqual(self.request("POST", "/v1/sessions/nope/prompts", {"id": "p2", "text": "x"})[0], 404)
        self.assertEqual(self.request("POST", "/v1/sessions/s1/prompts", {"text": "no id"})[0], 400)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/v1/sessions/s1/prompts", body=b"{not json",
                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual((response.status, "error" in json.loads(response.read())), (400, True))

    def test_answering_a_request_writes_its_decision(self):
        # The real hook holds a permission request; the screen's answer goes back through it to Claude Code.
        self.add_session(state="running")
        payload = {"session_id": "claude-s1", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                   "tool_input": {"command": "npm test"}, "cwd": str(self.project)}
        hook = subprocess.Popen(["/usr/bin/python3", "-I", str(ROOT / "Host" / "hook.py"), "hook", "--root",
                                 str(self.cfg.host)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                env={"PATH": "/usr/bin:/bin", "RELAY_SESSION": "s1"})
        self.addCleanup(lambda: hook.poll() is None and hook.kill())
        hook.stdin.write(json.dumps(payload))
        hook.stdin.close()
        (request,) = host_fakes.wait_until(lambda: self.app.ingest.poll() is not None and self.db.rows("requests"))
        status, state = self.request("GET", "/v1/state")
        (shown,) = state["requests"]
        self.assertEqual(set(shown), REQUEST_FIELDS)
        self.assertEqual((shown["kind"], shown["tool"], shown["input"], shown["status"]),
                         ("permission", "Bash", {"command": "npm test"}, "open"))
        self.assertEqual(state["sessions"][0]["state"], "needs_you")
        self.assertEqual(self.request("POST", f"/v1/requests/{request['id']}", {"answers": ["Red"]})[0], 400)
        self.assertEqual(self.request("POST", f"/v1/requests/{request['id']}", {"behavior": "allow"}),
                         (200, {"id": request["id"], "status": "answered"}))
        self.assertEqual(json.loads(hook.stdout.read()), permission_output("allow"))
        hook.wait(10)
        hook.stdout.close()
        answered = [e["data"] for e in self.db.events_after(0, 1000) if e["type"] == "request.answered"]
        self.assertEqual(answered, [{"id": request["id"], "behavior": "allow", "answers": None, "status": "answered"}])
        self.assertEqual(self.db.get("sessions", "s1")["state"], "running")
        self.assertEqual(self.request("POST", f"/v1/requests/{request['id']}", {"behavior": "deny"})[0], 409)
        # A question takes answers; the decision file holds them for the hook.
        self.db.upsert("requests", {"id": "s1-toolu_q", "session": "s1", "kind": "question", "status": "open",
                                    "opened": time.time(), "data": {"tool": "AskUserQuestion", "input": {}}})
        self.assertEqual(self.request("POST", "/v1/requests/s1-toolu_q", {"answers": ["Red"]})[0], 200)
        self.assertEqual(json.loads((self.cfg.control / "s1-toolu_q.decision.json").read_text()), {"answers": ["Red"]})
        self.assertEqual(self.request("POST", "/v1/requests/nope", {"behavior": "allow"})[0], 404)

    @unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
    def test_transfer_post_runs_a_transfer(self):
        status, body = self.request("POST", "/v1/sessions", {"cwd": str(self.project), "plan": None, "model": None,
                                                             "permissionMode": None})
        self.assertEqual(status, 201)
        session = body["session"]
        self.assertEqual(set(session), SESSION_FIELDS)
        self.assertEqual((session["plan"], session["state"], session["project"]), ("a", "starting", "gleam"))
        host_fakes.wait_until(lambda: self.app.tick() or self.db.get("sessions", session["id"])["state"] == "idle")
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
        self.assertEqual(state["sessions"][0]["plan"], "b")
        kinds = [(e["type"], e["data"].get("phase")) for e in self.db.events_after(0, 10000)
                 if e["type"] in ("transfer", "session.moved")]
        self.assertEqual(kinds, [("transfer", "started"), ("session.moved", None), ("transfer", "done")])
        # The terminal view, interrupting, and starting a session in a folder that isn't there.
        status, terminal = self.request("GET", f"/v1/sessions/{session['id']}/terminal")
        self.assertEqual((status, set(terminal)), (200, {"text"}))
        self.assertEqual(self.request("POST", f"/v1/sessions/{session['id']}/interrupt", {}), (202, {}))
        self.assertEqual(self.request("POST", "/v1/sessions", {"cwd": "/no/such/folder"})[0], 400)

    def test_timeline_projects_settings_and_doctor(self):
        self.add_session()
        seqs = [self.db.add_event("s1", "message.user", {"text": str(i), "promptId": None}) for i in range(5)]
        self.db.add_event("other", "notice", {"text": "elsewhere", "level": "info"})
        status, page = self.request("GET", f"/v1/sessions/s1/timeline?before={seqs[4]}&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(([e["seq"] for e in page["events"]], page["more"]), ([seqs[2], seqs[3]], True))
        status, page = self.request("GET", "/v1/sessions/s1/timeline")
        self.assertEqual(([e["seq"] for e in page["events"]], page["more"]), (seqs, False))
        self.assertEqual(self.request("GET", "/v1/sessions/nope/timeline")[0], 404)
        (self.cfg.projects_root / "relay").mkdir()
        (self.cfg.projects_root / ".hidden").mkdir()
        (self.cfg.projects_root / "notes.txt").write_text("")
        self.assertEqual(self.request("GET", "/v1/projects"), (200, {
            "root": str(self.cfg.projects_root),
            "projects": [{"name": "gleam", "path": str(self.project)},
                         {"name": "relay", "path": str(self.cfg.projects_root / "relay")}]}))
        self.assertEqual(self.request("POST", "/v1/settings", {"autoTransfer": False})[0], 404)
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
