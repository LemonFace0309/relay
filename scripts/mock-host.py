#!/usr/bin/env python3
"""A stand-in for Relay Host's API v1, for working on Relay for Mac without the Mac mini.

It follows docs/superpowers/specs/2026-11-25-relay-host-api.md: the contract's example state
(three plans, five sessions, an open question), one live event stream, and every route.
A few seconds after the first stream opens it plays a scripted turn in "Checkout flow fix":
your prompt, two tool steps, a permission request, and once you answer, the reply.
Every prompt you send plays the same turn in its session, going queued, sent, delivered.

    python3 scripts/mock-host.py [--port 7799] [--token mock-token]

Then pair Relay for Mac with http://127.0.0.1:7799 and the token. Routes for testing, same token:

    POST /mock/turn?session=<id>    play the scripted turn in a session
    POST /mock/drop                 end every open event stream, so clients reconnect
    POST /mock/offline?seconds=N    drop every request for N seconds, as if the network were down
"""
import argparse
import json
import re
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

GLEAM = "/Users/charles/Developer/gleam"
RELAY = "/Users/charles/Developer/relay"
VIDEOS = "/Users/charles/Developer/videos"

CHECKOUT = "7f3c9a1e-5b2d-4c1a-9e8f-1a2b3c4d5e6f"
ONBOARDING = "2a9d4e7b-8c1f-4a3e-b6d5-0f1e2d3c4b5a"
SPIKE = "c4e8f2a6-1b3d-4f5e-8a7c-9d0e1f2a3b4c"
REEL = "9b1c3d5e-7f2a-4b6c-8d0e-2f4a6c8e0b1d"
CLEANUP = "5d7f9b1c-3e5a-4c7e-9f1b-3d5f7a9c1e3b"

REPLY_ALLOWED = """The discount applied **twice** when a saved cart was restored: `restoreCart` ran the coupon step again.

- Fixed the restore path in `src/cart.ts`
- Added a test that restores a cart twice

All 48 tests pass, and the fix is pushed to `fix/coupon`."""

REPLY_DENIED = "Understood, I won't push. The fix is committed on `fix/coupon`, ready when you are."


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def clock(seconds):
    return datetime.fromtimestamp(seconds).strftime("%-I:%M %p")


class Host:
    """The mock's state and event log. Every change is an event, stored before it's sent."""

    def __init__(self, ping):
        self.ping = ping
        self.lock = threading.Condition()
        self.events = []
        self.generation = 0
        self.offline_until = 0.0
        self.streams = 0
        self.autoplayed = False
        self.prompts = {}
        self.requests = {}
        self.answered = {}
        self.turn_locks = {}
        self.interrupted = set()
        self.settings = {"autoTransfer": True}
        now = time.time()
        self.plans = [
            {"id": "a", "label": "charles.liu0309", "priority": 0, "current": True, "signedIn": True,
             "emailMasked": "ch•••@gmail.com", "subscription": "max", "status": "ok", "loginExpiresAt": now + 30 * 86400,
             "usage": {"fiveHour": {"usedPercentage": 12.0, "resetsAt": now + 2 * 3600 + 40 * 60},
                       "sevenDay": {"usedPercentage": 78.0, "resetsAt": now + 3 * 86400 + 5 * 3600},
                       "observedAt": now - 60}},
            {"id": "b", "label": "work", "priority": 1, "current": False, "signedIn": True,
             "emailMasked": "ch•••@relay.dev", "subscription": "max", "status": "ok", "loginExpiresAt": now + 20 * 86400,
             "usage": {"fiveHour": {"usedPercentage": 22.0, "resetsAt": now + 4 * 3600},
                       "sevenDay": {"usedPercentage": 40.0, "resetsAt": now + 5 * 86400},
                       "observedAt": now - 20 * 60}},
            {"id": "c", "label": "studio", "priority": 2, "current": False, "signedIn": False,
             "emailMasked": None, "subscription": None, "status": "signed_out", "loginExpiresAt": None, "usage": None},
        ]
        self.sessions = [
            self.session(CHECKOUT, GLEAM, "Checkout flow fix", "idle", now - 7200),
            self.session(ONBOARDING, GLEAM, "Onboarding copy", "needs_you", now - 5400),
            self.session(SPIKE, RELAY, "Host spike", "idle", now - 3600),
            self.session(REEL, VIDEOS, "Day 12 reel edit", "parked", now - 86400),
            self.session(CLEANUP, GLEAM, "Lesson list cleanup", "stopped", now - 2 * 86400),
        ]
        self.seed(now)

    @staticmethod
    def session(sid, cwd, title, state, created):
        return {"id": sid, "plan": "a", "cwd": cwd, "project": cwd.rsplit("/", 1)[-1], "title": title,
                "state": state, "created": created, "updated": created, "model": "opus", "permissionMode": "default"}

    def seed(self, now):
        t = now - 3000
        self.emit(CHECKOUT, "message.user", {"text": "Find why checkout totals are off for saved carts", "promptId": None}, t)
        self.emit(CHECKOUT, "tool.started", {"toolUseId": "toolu_seed1", "tool": "Grep", "summary": "applyCoupon"}, t + 4)
        self.emit(CHECKOUT, "tool.finished", {"toolUseId": "toolu_seed1", "tool": "Grep", "ok": True, "error": None}, t + 5)
        self.emit(CHECKOUT, "tool.started", {"toolUseId": "toolu_seed2", "tool": "Read", "summary": GLEAM + "/src/cart.ts"}, t + 6)
        self.emit(CHECKOUT, "tool.finished", {"toolUseId": "toolu_seed2", "tool": "Read", "ok": True, "error": None}, t + 6.4)
        self.emit(CHECKOUT, "session.moved", {"from": "b", "to": "a", "reason": "limit"}, t + 30)
        self.emit(CHECKOUT, "notice", {"text": "Moved to charles.liu0309 at the usage limit · work resets " + clock(now + 4 * 3600),
                                       "level": "info"}, t + 30.5)
        self.emit(CHECKOUT, "message.assistant", {"text": (
            "Found it. `restoreCart` calls `applyCoupon` again on a cart that already has the discount:\n\n"
            "```ts\nconst cart = restoreCart(saved)\nreturn applyCoupon(cart, saved.coupon)\n```\n\n"
            "Want me to fix it and add a test?")}, t + 40)
        self.emit(CHECKOUT, "session.state", {"state": "idle", "error": None}, t + 41)

        question = {"id": ONBOARDING + "-toolu_seedq", "session": ONBOARDING, "kind": "question", "tool": "AskUserQuestion",
                    "input": {"questions": [{"question": "Which tone should the welcome screen use?", "header": "Tone",
                                             "multiSelect": False,
                                             "options": [{"label": "Warm", "description": "Friendly, a little playful"},
                                                         {"label": "Direct", "description": "Short and plain"},
                                                         {"label": "Formal", "description": "Careful and complete"}]}]},
                    "status": "open", "opened": now - 600}
        self.emit(ONBOARDING, "message.user", {"text": "Rewrite the onboarding copy for the welcome screen", "promptId": None}, now - 700)
        self.emit(ONBOARDING, "tool.started", {"toolUseId": "toolu_seed3", "tool": "Read",
                                               "summary": GLEAM + "/src/onboarding/Welcome.tsx"}, now - 690)
        self.emit(ONBOARDING, "tool.finished", {"toolUseId": "toolu_seed3", "tool": "Read", "ok": True, "error": None}, now - 689)
        self.open_request(question)
        self.emit(SPIKE, "message.user", {"text": "Sketch the host's event table", "promptId": None}, now - 3500)
        self.emit(SPIKE, "message.assistant", {"text": "Sketched in `Host/db.py`: one `events` table with an increasing `seq`."}, now - 3400)
        threading.Thread(target=self.answer_question_later, args=(question["id"],), daemon=True).start()

    # Events and state

    def emit(self, session, kind, data, t=None):
        with self.lock:
            event = {"seq": len(self.events) + 1, "t": round(t if t is not None else time.time(), 3),
                     "session": session, "type": kind, "data": data}
            self.events.append(event)
            self.lock.notify_all()
            return event

    def find(self, sid):
        return next((s for s in self.sessions if s["id"] == sid), None)

    def plan(self, pid):
        return next((p for p in self.plans if p["id"] == pid), None)

    def set_state(self, sid, state, error=None):
        session = self.find(sid)
        if session:
            session["state"] = state
            session["updated"] = time.time()
        self.emit(sid, "session.state", {"state": state, "error": error})

    def set_prompt(self, pid, status):
        prompt = self.prompts[pid]
        prompt["status"] = status
        self.emit(prompt["session"], "prompt.status", {"id": pid, "status": status})

    def state(self):
        with self.lock:
            return {"plans": self.plans, "sessions": self.sessions,
                    "requests": [r for r in self.requests.values() if r["status"] == "open"],
                    "settings": self.settings, "lastSeq": len(self.events),
                    "host": {"version": "1", "claudeVersion": "2.1.330"}}

    # Requests

    def open_request(self, request):
        with self.lock:
            self.requests[request["id"]] = request
            self.answered[request["id"]] = threading.Event()
        self.emit(request["session"], "request.opened", {"request": request}, request["opened"])
        self.set_state(request["session"], "needs_you")

    def answer(self, rid, body):
        with self.lock:
            request = self.requests.get(rid)
            if not request or request["status"] != "open":
                return None
            request["status"] = "answered"
            request["answer"] = body
        self.emit(request["session"], "request.answered",
                  {"id": rid, "behavior": body.get("behavior"), "answers": body.get("answers")})
        self.answered[rid].set()
        return request

    def wait_for_answer(self, rid, hold=300):
        if not self.answered[rid].wait(hold):
            with self.lock:
                self.requests[rid]["status"] = "expired"
            return None
        return self.requests[rid]["answer"]

    def answer_question_later(self, rid):
        answer = self.wait_for_answer(rid, hold=86400)
        if answer is None:
            return
        session = self.requests[rid]["session"]
        self.set_state(session, "running")
        time.sleep(0.8)
        tone = (answer.get("answers") or ["Warm"])[0]
        self.emit(session, "message.assistant", {"text": "Going with a **%s** tone. The new copy is in `Welcome.tsx`." % tone})
        self.set_state(session, "idle")

    # The scripted turn

    def turn_lock(self, sid):
        with self.lock:
            return self.turn_locks.setdefault(sid, threading.Lock())

    def step(self, sid, seconds):
        time.sleep(seconds)
        if sid in self.interrupted:
            raise InterruptedError

    def tool(self, sid, name, summary, seconds):
        tool_id = "toolu_" + uuid.uuid4().hex[:10]
        self.emit(sid, "tool.started", {"toolUseId": tool_id, "tool": name, "summary": summary})
        self.step(sid, seconds)
        self.emit(sid, "tool.finished", {"toolUseId": tool_id, "tool": name, "ok": True, "error": None})

    def play_turn(self, sid, text, prompt_id=None):
        with self.turn_lock(sid):
            self.interrupted.discard(sid)
            session = self.find(sid)
            try:
                if prompt_id:
                    if session["state"] == "parked":
                        self.set_state(sid, "starting")
                        self.step(sid, 1.0)
                    self.step(sid, 0.6)
                    self.set_prompt(prompt_id, "sent")
                    self.step(sid, 0.4)
                self.emit(sid, "message.user", {"text": text, "promptId": prompt_id})
                if prompt_id:
                    self.set_prompt(prompt_id, "delivered")
                if session["title"] is None:
                    session["title"] = text if len(text) <= 60 else text[:59].rstrip() + "…"
                    self.emit(sid, "session.updated", {"session": session})
                self.set_state(sid, "running")
                self.step(sid, 0.8)
                self.tool(sid, "Read", session["cwd"] + "/src/cart.ts", 0.5)
                self.step(sid, 0.3)
                self.tool(sid, "Bash", "bun test", 1.2)
                self.step(sid, 0.5)
                request = {"id": sid + "-toolu_" + uuid.uuid4().hex[:8], "session": sid, "kind": "permission",
                           "tool": "Bash", "input": {"command": "git push origin fix/coupon",
                                                     "description": "Push the fix to the remote"},
                           "status": "open", "opened": time.time()}
                self.open_request(request)
                answer = self.wait_for_answer(request["id"])
                if answer is None:
                    self.emit(sid, "notice", {"text": "Nobody answered in time. Claude's own dialog is in the terminal.",
                                              "level": "warn"})
                    return
                self.set_state(sid, "running")
                if answer.get("behavior") == "allow":
                    self.tool(sid, "Bash", "git push origin fix/coupon", 0.8)
                    reply = REPLY_ALLOWED
                else:
                    reply = REPLY_DENIED
                self.step(sid, 0.6)
                self.emit(sid, "message.assistant", {"text": reply})
                self.set_state(sid, "idle")
                self.use_some_of_the_plan()
            except InterruptedError:
                self.set_state(sid, "idle")

    def use_some_of_the_plan(self):
        plan = next(p for p in self.plans if p["current"])
        if plan["usage"] and plan["usage"]["fiveHour"]:
            window = plan["usage"]["fiveHour"]
            window["usedPercentage"] = min(100.0, window["usedPercentage"] + 3.0)
            plan["usage"]["observedAt"] = time.time()
            self.emit(None, "plan.usage", {"plan": plan["id"], "usage": plan["usage"]})

    def stream_opened(self):
        with self.lock:
            self.streams += 1
            first = not self.autoplayed
            self.autoplayed = True
        return first

    # Transfer all

    def transfer(self, target):
        transfer_id = uuid.uuid4().hex[:8]
        source = next(p for p in self.plans if p["current"])

        def run():
            time.sleep(0.3)
            self.emit(None, "transfer", {"id": transfer_id, "target": target["id"], "phase": "started", "reason": "button"})
            for session in self.sessions:
                if session["state"] == "stopped":
                    continue
                time.sleep(0.25)
                session["plan"] = target["id"]
                self.emit(session["id"], "session.moved", {"from": source["id"], "to": target["id"], "reason": "transfer"})
            source["current"] = False
            target["current"] = True
            self.emit(None, "plan.status", {"plan": source})
            self.emit(None, "plan.status", {"plan": target})
            self.emit(None, "transfer", {"id": transfer_id, "target": target["id"], "phase": "done", "reason": "button"})
            resets = (source.get("usage") or {}).get("fiveHour") or {}
            tail = " · %s resets %s" % (source["label"], clock(resets["resetsAt"])) if resets.get("resetsAt") else ""
            self.emit(None, "notice", {"text": "Moved to %s%s" % (target["label"], tail), "level": "info"})

        threading.Thread(target=run, daemon=True).start()
        return {"id": transfer_id, "target": target["id"], "phase": "started"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockRelayHost/1"

    def log_message(self, format, *args):
        pass

    @property
    def host(self):
        return self.server.relay

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def route(self, method):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        body = self.read_body()
        if self.headers.get("Authorization") != "Bearer " + self.server.token:
            return self.reply(401, {"error": "unauthorized"}, method, url.path)
        if url.path.startswith("/mock/"):
            return self.mock_route(url.path, query)
        if time.time() < self.host.offline_until:
            log("dropped while offline: %s %s" % (method, url.path))
            self.close_connection = True
            return
        for pattern, handler in ROUTES.get(method, []):
            match = re.fullmatch(pattern, url.path)
            if match:
                return handler(self, query, body, *match.groups())
        self.reply(404, {"error": "No such route."}, method, url.path)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def reply(self, status, payload, method=None, path=None, note=""):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        log("%s %s %d%s" % (method or self.command, path or urlparse(self.path).path, status, note))

    # The API

    def get_state(self, query, body):
        self.reply(200, self.host.state())

    def get_events(self, query, body):
        header = self.headers.get("Last-Event-ID")
        after = header if header is not None else (query.get("after") or ["0"])[0]
        last = int(after) if after.isdigit() else 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        # URLSession hands a stream's response over only once body bytes arrive, so say something at once.
        self.wfile.write(b": ready\n\n")
        self.wfile.flush()
        self.close_connection = True
        host = self.host
        with host.lock:
            generation = host.generation
        log("stream opened, Last-Event-ID %s, sending from %d" % (header if header is not None else "none", last + 1))
        if host.stream_opened() and self.server.autoplay:
            threading.Thread(target=self.autoplay, daemon=True).start()
        last_write = time.monotonic()
        try:
            while True:
                with host.lock:
                    if len(host.events) <= last and host.generation == generation:
                        host.lock.wait(timeout=0.5)
                    if host.generation != generation or time.time() < host.offline_until:
                        break
                    pending = host.events[last:]
                for event in pending:
                    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(("id: %d\nevent: %s\ndata: %s\n\n" % (event["seq"], event["type"], data)).encode())
                    last = event["seq"]
                if pending:
                    self.wfile.flush()
                    last_write = time.monotonic()
                elif time.monotonic() - last_write >= host.ping:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_write = time.monotonic()
        except (BrokenPipeError, ConnectionResetError):
            pass
        with host.lock:
            host.streams -= 1
        log("stream closed after event %d" % last)

    def autoplay(self):
        time.sleep(3)
        self.host.play_turn(CHECKOUT, "Fix the coupon bug in checkout and add a test")

    def get_timeline(self, query, body, sid):
        before = int((query.get("before") or [str(len(self.host.events) + 1)])[0])
        limit = int((query.get("limit") or ["200"])[0])
        with self.host.lock:
            older = [e for e in self.host.events if e["session"] == sid and e["seq"] < before]
        self.reply(200, {"events": older[-limit:], "more": len(older) > limit})

    def post_session(self, query, body):
        cwd = body.get("cwd") or ""
        if not cwd.startswith("/"):
            return self.reply(400, {"error": "cwd must be an absolute path."})
        session = Host.session(str(uuid.uuid4()), cwd, None, "starting", time.time())
        session.update({"plan": body.get("plan") or next(p["id"] for p in self.host.plans if p["current"]),
                        "model": body.get("model"), "permissionMode": body.get("permissionMode")})
        self.host.sessions.append(session)
        self.host.emit(session["id"], "session.created", {"session": session})
        threading.Timer(1.5, self.host.set_state, args=(session["id"], "idle")).start()
        self.reply(201, {"session": session}, note=" %s in %s" % (session["id"], cwd))

    def post_prompt(self, query, body, sid):
        session = self.host.find(sid)
        if not session:
            return self.reply(404, {"error": "No such session."})
        pid, text = body.get("id"), body.get("text")
        if not pid or not text:
            return self.reply(400, {"error": "A prompt needs an id and text."})
        with self.host.lock:
            existing = self.host.prompts.get(pid)
            if not existing:
                self.host.prompts[pid] = {"session": sid, "text": text, "status": "queued"}
        if existing:
            return self.reply(202, {"id": pid, "status": existing["status"]}, note=" prompt %s again: %s" % (pid, existing["status"]))
        self.host.emit(sid, "prompt.status", {"id": pid, "status": "queued"})
        threading.Thread(target=self.host.play_turn, args=(sid, text, pid), daemon=True).start()
        self.reply(202, {"id": pid, "status": "queued"}, note=" prompt %s new" % pid)

    def post_interrupt(self, query, body, sid):
        self.host.interrupted.add(sid)
        self.reply(202, {})

    def get_terminal(self, query, body, sid):
        session = self.host.find(sid) or {}
        self.reply(200, {"text": "╭─ Claude Code ─╮\n│ %s │\n╰───────────────╯\n> " % session.get("cwd", "")})

    def post_transfer(self, query, body):
        target = self.host.plan(body.get("plan"))
        if not target:
            return self.reply(404, {"error": "No such plan."})
        if not target["signedIn"]:
            return self.reply(409, {"error": "%s is signed out." % target["label"]})
        if target["current"]:
            return self.reply(409, {"error": "%s is already the current plan." % target["label"]})
        self.reply(202, {"transfer": self.host.transfer(target)}, note=" to %s" % target["id"])

    def post_request(self, query, body, rid):
        request = self.host.answer(rid, body)
        if not request:
            return self.reply(409, {"error": "This request isn't open."})
        self.reply(200, {"id": rid, "status": "answered"}, note=" %s" % json.dumps(body))

    def post_plan(self, query, body):
        label = body.get("label")
        if not label:
            return self.reply(400, {"error": "A plan needs a label."})
        taken = {p["id"] for p in self.host.plans}
        pid = body.get("id") or next(c for c in "abcdefghijklmnopqrstuvwxyz" if c not in taken)
        plan = {"id": pid, "label": label, "priority": len(self.host.plans), "current": False, "signedIn": False,
                "emailMasked": None, "subscription": None, "status": "signed_out", "loginExpiresAt": None, "usage": None}
        self.host.plans.append(plan)
        self.host.emit(None, "plan.status", {"plan": plan})
        self.reply(201, {"plan": plan, "signin": {"url": "https://claude.ai/oauth/authorize?code=true&mock=" + pid}})

    def post_code(self, query, body, pid):
        plan = self.host.plan(pid)
        if not plan:
            return self.reply(404, {"error": "No such plan."})
        plan.update({"signedIn": True, "status": "ok", "emailMasked": "ne•••@gmail.com", "subscription": "pro"})
        self.host.emit(None, "plan.status", {"plan": plan})
        self.reply(200, {"plan": plan})

    def post_settings(self, query, body):
        if isinstance(body.get("autoTransfer"), bool):
            self.host.settings["autoTransfer"] = body["autoTransfer"]
        self.reply(200, {"settings": self.host.settings}, note=" %s" % json.dumps(self.host.settings))

    def get_projects(self, query, body):
        names = ["Daygram", "OpenCut", "Tracker", "gleam", "relay", "videos"]
        self.reply(200, {"root": "/Users/charles/Developer",
                         "projects": [{"name": n, "path": "/Users/charles/Developer/" + n} for n in names]})

    def get_doctor(self, query, body):
        self.reply(200, {"checks": [
            {"name": "Plan a signed in", "ok": True, "detail": None},
            {"name": "Plan b signed in", "ok": True, "detail": None},
            {"name": "Plan c signed in", "ok": False, "detail": "Run Add plan again"},
            {"name": "tmux server running", "ok": True, "detail": None},
        ]})

    # Test controls

    def mock_route(self, path, query):
        host = self.host
        if path == "/mock/turn":
            sid = (query.get("session") or [CHECKOUT])[0]
            if not host.find(sid):
                return self.reply(404, {"error": "No such session."})
            threading.Thread(target=host.play_turn, args=(sid, "Fix the coupon bug in checkout and add a test"),
                             daemon=True).start()
            return self.reply(202, {})
        if path == "/mock/drop":
            with host.lock:
                host.generation += 1
                host.lock.notify_all()
            return self.reply(200, {"dropped": True})
        if path == "/mock/offline":
            seconds = float((query.get("seconds") or ["10"])[0])
            with host.lock:
                host.offline_until = time.time() + seconds
                host.lock.notify_all()
            return self.reply(200, {"offlineFor": seconds})
        self.reply(404, {"error": "No such mock route."})


ROUTES = {
    "GET": [
        (r"/v1/state", Handler.get_state),
        (r"/v1/events", Handler.get_events),
        (r"/v1/sessions/([^/]+)/timeline", Handler.get_timeline),
        (r"/v1/sessions/([^/]+)/terminal", Handler.get_terminal),
        (r"/v1/projects", Handler.get_projects),
        (r"/v1/doctor", Handler.get_doctor),
    ],
    "POST": [
        (r"/v1/sessions", Handler.post_session),
        (r"/v1/sessions/([^/]+)/prompts", Handler.post_prompt),
        (r"/v1/sessions/([^/]+)/interrupt", Handler.post_interrupt),
        (r"/v1/transfer", Handler.post_transfer),
        (r"/v1/requests/([^/]+)", Handler.post_request),
        (r"/v1/plans", Handler.post_plan),
        (r"/v1/plans/([^/]+)/code", Handler.post_code),
        (r"/v1/settings", Handler.post_settings),
    ],
}


def main():
    parser = argparse.ArgumentParser(description="A mock Relay Host API for Relay for Mac.")
    parser.add_argument("--port", type=int, default=7799)
    parser.add_argument("--token", default="mock-token")
    parser.add_argument("--ping", type=float, default=15.0, help="seconds between : ping comments")
    parser.add_argument("--no-autoplay", action="store_true", help="don't play a turn when the first stream opens")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    server.relay = Host(args.ping)
    server.token = args.token
    server.autoplay = not args.no_autoplay
    log("Mock Relay Host on http://127.0.0.1:%d, token %s" % (args.port, args.token))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
