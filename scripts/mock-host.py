#!/usr/bin/env python3
"""A stand-in for Relay Host's API v1, for working on Relay for Mac's panel without the Mac mini.

It follows docs/superpowers/specs/2026-11-25-relay-host-api.md for what the panel uses: three plans, three served
folders (one blocked by the mini's Claude app), the Claude Code in use, one live event stream, moving everything to
another plan, adding a plan, adding and removing a folder, the project list and the host checks.

    python3 scripts/mock-host.py [--port 7799] [--token mock-token]

Then pair Relay for Mac with http://127.0.0.1:7799 and the token, or launch it with RELAY_FOR_MAC_HOST and
RELAY_FOR_MAC_TOKEN set to them. Routes for testing, same token:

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
from urllib.parse import parse_qs, unquote, urlparse

DEVELOPER = "/Users/charles/Developer"
PROJECTS = ["Daygram", "OpenCut", "Tracker", "gleam", "pathlete", "relay", "videos"]


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def clock(seconds):
    return datetime.fromtimestamp(seconds).strftime("%-I:%M %p")


def folder(name, state="serving", detail=""):
    url = "https://claude.ai/code?environment=env_mock_" + name if state == "serving" else None
    return {"name": name, "path": DEVELOPER + "/" + name, "spawn": "same-dir", "state": state, "url": url,
            "detail": detail}


class Host:
    """The mock's state and event log. Every change is an event, stored before it's sent."""

    def __init__(self, ping):
        self.ping = ping
        self.lock = threading.Condition()
        self.events = []
        self.generation = 0
        self.offline_until = 0.0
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
        self.folders = [
            folder("relay"),
            folder("gleam"),
            folder("pathlete", "blocked", "The Claude app on the mini serves pathlete. Turn Remote Control off for it "
                                          "there, and Relay serves it again within 5 minutes."),
        ]
        self.claude = {"version": "2.1.332", "candidate": None, "checkedAt": now - 2 * 3600, "result": "current",
                       "step": None, "detail": None}

    # Events and state

    def emit(self, kind, data, t=None):
        with self.lock:
            event = {"seq": len(self.events) + 1, "t": round(t if t is not None else time.time(), 3),
                     "session": None, "type": kind, "data": data}
            self.events.append(event)
            self.lock.notify_all()
            return event

    def plan(self, pid):
        return next((p for p in self.plans if p["id"] == pid), None)

    def state(self):
        with self.lock:
            return {"plans": self.plans, "folders": self.folders, "claude": self.claude, "notices": [],
                    "lastSeq": len(self.events), "host": {"version": "1", "claudeVersion": self.claude["version"]}}

    # Folders

    def add_folder(self, path):
        name = path.rstrip("/").rsplit("/", 1)[-1]
        with self.lock:
            if any(f["name"] == name for f in self.folders):
                return None
            added = folder(name, "starting")
            self.folders.append(added)
        self.emit("folder.state", {"folder": added})

        def serving():
            with self.lock:
                if added not in self.folders:
                    return
                added.update(folder(name))
            self.emit("folder.state", {"folder": added})

        threading.Timer(1.5, serving).start()
        return added

    def remove_folder(self, name):
        with self.lock:
            found = next((f for f in self.folders if f["name"] == name), None)
            if found is None:
                return False
            self.folders.remove(found)
        self.emit("folder.state", {"folder": dict(found, state="stopped", url=None)})
        return True

    # Move everything

    def transfer(self, target):
        transfer_id = uuid.uuid4().hex[:8]
        source = next(p for p in self.plans if p["current"])

        def run():
            time.sleep(0.3)
            self.emit("transfer", {"id": transfer_id, "target": target["id"], "phase": "started", "reason": "button",
                                   "relaunch": False})
            time.sleep(1.5)  # the servers stop and start again under the target
            source["current"] = False
            target["current"] = True
            self.emit("plan.status", {"plan": source})
            self.emit("plan.status", {"plan": target})
            resets = (source.get("usage") or {}).get("fiveHour") or {}
            tail = " · %s resets %s" % (source["label"], clock(resets["resetsAt"])) if resets.get("resetsAt") else ""
            self.emit("notice", {"text": "Moved to %s%s" % (target["label"], tail), "level": "info"})
            self.emit("transfer", {"id": transfer_id, "target": target["id"], "phase": "done", "reason": "button",
                                   "relaunch": False})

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

    def do_DELETE(self):
        self.route("DELETE")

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
                return handler(self, query, body, *map(unquote, match.groups()))
        self.reply(404, {"error": "There's no such route."}, method, url.path)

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
        log("stream closed after event %d" % last)

    def post_transfer(self, query, body):
        target = self.host.plan(body.get("plan"))
        if not target:
            return self.reply(404, {"error": "No such plan."})
        if not target["signedIn"]:
            return self.reply(409, {"error": "%s is signed out." % target["label"]})
        if target["current"]:
            return self.reply(409, {"error": "%s is already the current plan." % target["label"]})
        self.reply(202, {"transfer": self.host.transfer(target)}, note=" to %s" % target["id"])

    def post_plan(self, query, body):
        label = body.get("label")
        if not label:
            return self.reply(400, {"error": "The request needs label as text."})
        plan = self.host.plan(body.get("id")) if body.get("id") else None
        if plan is not None:  # signing a plan in again: the same plan, with a new link
            plan["label"] = label
        else:
            taken = {p["id"] for p in self.host.plans}
            pid = body.get("id") or next(c for c in "abcdefghijklmnopqrstuvwxyz" if c not in taken)
            plan = {"id": pid, "label": label, "priority": len(self.host.plans), "current": False, "signedIn": False,
                    "emailMasked": None, "subscription": None, "status": "signed_out", "loginExpiresAt": None,
                    "usage": None}
            self.host.plans.append(plan)
        pid = plan["id"]
        self.host.emit("plan.status", {"plan": plan})
        self.reply(201, {"plan": plan, "signin": {"url": "https://claude.ai/oauth/authorize?code=true&mock=" + pid}})

    def post_code(self, query, body, pid):
        plan = self.host.plan(pid)
        if not plan:
            return self.reply(404, {"error": "No such plan."})
        plan.update({"signedIn": True, "status": "ok", "emailMasked": "ne•••@gmail.com", "subscription": "pro"})
        self.host.emit("plan.status", {"plan": plan})
        self.reply(200, {"plan": plan})

    def post_folder(self, query, body):
        path = body.get("path") or ""
        if not path.startswith("/"):
            return self.reply(400, {"error": "The request needs path as text."})
        added = self.host.add_folder(path)
        if added is None:
            return self.reply(409, {"error": "A folder with that name is already served."})
        self.reply(201, {"folder": added}, note=" %s" % added["name"])

    def delete_folder(self, query, body, name):
        if not self.host.remove_folder(name):
            return self.reply(404, {"error": "There's no such folder."})
        self.reply(200, {}, note=" %s" % name)

    def get_projects(self, query, body):
        self.reply(200, {"root": DEVELOPER, "projects": [{"name": n, "path": DEVELOPER + "/" + n} for n in PROJECTS]})

    def get_doctor(self, query, body):
        self.reply(200, {"checks": [
            {"name": "Claude Code", "ok": True, "detail": "2.1.332 at ~/Library/Application Support/Claude Relay/host/claude/2.1.332/claude"},
            {"name": "Plan a signed in", "ok": True, "detail": "ch•••@gmail.com, max"},
            {"name": "Plan b signed in", "ok": True, "detail": "ch•••@relay.dev, max"},
            {"name": "Plan c signed in", "ok": False, "detail": "Signed out. To sign it in again, choose Sign in again… on the plan in Relay for Mac, or run on the mini: python3 -m Host plans login c"},
        ]})

    # Test controls

    def mock_route(self, path, query):
        host = self.host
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
        (r"/v1/projects", Handler.get_projects),
        (r"/v1/doctor", Handler.get_doctor),
    ],
    "POST": [
        (r"/v1/transfer", Handler.post_transfer),
        (r"/v1/plans", Handler.post_plan),
        (r"/v1/plans/([^/]+)/code", Handler.post_code),
        (r"/v1/folders", Handler.post_folder),
    ],
    "DELETE": [
        (r"/v1/folders/([^/]+)", Handler.delete_folder),
    ],
}


def main():
    parser = argparse.ArgumentParser(description="A mock Relay Host API for Relay for Mac's panel.")
    parser.add_argument("--port", type=int, default=7799)
    parser.add_argument("--token", default="mock-token")
    parser.add_argument("--ping", type=float, default=15.0, help="seconds between : ping comments")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    server.relay = Host(args.ping)
    server.token = args.token
    log("Mock Relay Host on http://127.0.0.1:%d, token %s" % (args.port, args.token))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
