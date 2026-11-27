"""Relay Host's HTTP API, v1: docs/superpowers/specs/2026-11-25-relay-host-api.md, which Relay for Mac follows too.

JSON over HTTP on 127.0.0.1 only; `tailscale serve` publishes it to the tailnet over HTTPS. Every request needs
`Authorization: Bearer <device token>`, and only the token's SHA-256 is stored. GET /v1/events is the live stream
(Server-Sent Events): it resumes after Last-Event-ID or ?after=, sends each event once, and sends `: ping` every
heartbeat (15 s on the mini). Events are stored before they're sent, so a screen that reconnects misses nothing.
"""
from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from Host import VERSION, HostError
from Host.db import request_object, session_object, set_state
from Host.ingest import open_requests

log = logging.getLogger("relay.host")

MAX_BODY = 4 * 1024 * 1024
LAST_SEEN_EVERY = 60.0
TIMELINE_LIMIT = 200
ID = r"([A-Za-z0-9._-]+)"
NAME = r"([^/]+)"  # a folder's name: any letters but /, percent-encoded in the path ("My%20App", "caf%C3%A9")


class APIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, app, port: int = 7788, heartbeat: float = 15.0, poll: float = 0.25):
        self.app = app
        self.heartbeat = heartbeat
        self.poll = poll
        self.closing = threading.Event()
        self._thread = None
        super().__init__(("127.0.0.1", port), Handler)  # never another interface: tailscale serve publishes it

    def start(self) -> None:
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="relay-api", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.closing.set()  # ends every open event stream
        self.shutdown()
        self.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


def _text(body: dict, key: str, required: bool = False):
    value = body.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise HostError(f"The request needs {key} as text.", 400)
    return value


def _int(query: dict, key: str, default=None):
    values = query.get(key)
    if not values or values[0] == "":
        return default
    try:
        return int(values[0])
    except ValueError:
        raise HostError(f"{key} is a whole number.", 400) from None


def frame(event: dict) -> bytes:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n".encode("utf-8")


def write_decision(cfg, rid: str, decision: dict) -> None:
    """The answer the held hook is polling for (Host/hook.py), written whole."""
    control = Path(cfg.control)
    control.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = control / f".{rid}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(decision, ensure_ascii=False))
    os.replace(tmp, control / f"{rid}.decision.json")


# Routes

def state(h, app, query, body):
    with app.db.snapshot():  # one moment: lastSeq matches what's drawn, and the stream resumes after it
        last = app.db.last_seq()
        plans = app.plans.objects()
        sessions = [session_object(r) for r in app.db.rows("sessions", "archived = 0", order="created")]
        requests = [request_object(r) for r in app.db.rows("requests", "status = 'open'", order="opened")]
        claude = app.updater.status()
        folders = app.servers.states()
        notices = app.sessions.waiting()  # what a screen that wasn't connected then still needs to hear
    return 200, {"plans": plans, "sessions": sessions, "requests": requests, "folders": folders, "lastSeq": last,
                 "host": {"version": VERSION, "claudeVersion": claude["version"]}, "claude": claude,
                 "notices": notices}


def events(h, app, query, body):
    cursor = h.headers.get("Last-Event-ID")
    if cursor is None:
        cursor = (query.get("after") or [None])[0]
    try:
        # With no cursor the stream starts with what happens next; a screen loads /v1/state first for the rest.
        after = app.db.last_seq() if cursor in (None, "") else int(cursor)
    except ValueError:
        raise HostError("Last-Event-ID and after are event numbers.", 400) from None
    h.close_connection = True
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Connection", "close")
    h.end_headers()
    # URLSession hands a stream to the app only once body bytes arrive, so say something at once.
    h.wfile.write(b": ready\n\n")
    server, last, pinged = h.server, after, time.monotonic()
    while not server.closing.is_set():
        batch = app.db.events_after(last, 500)
        for event in batch:
            h.wfile.write(frame(event))
            last = event["seq"]
        if batch:
            continue
        if time.monotonic() - pinged >= server.heartbeat:
            h.wfile.write(b": ping\n\n")
            pinged = time.monotonic()
        server.closing.wait(server.poll)
    return None


def timeline(h, app, sid, query, body):
    limit = max(1, min(1000, _int(query, "limit", TIMELINE_LIMIT)))
    found, more = app.sessions.timeline(sid, _int(query, "before"), limit)
    return 200, {"events": found, "more": more}


def create_session(h, app, query, body):
    sid = app.sessions.create(_text(body, "cwd", required=True), _text(body, "plan"), _text(body, "model"),
                              _text(body, "permissionMode"))
    return 201, {"session": session_object(app.db.get("sessions", sid))}


def post_prompt(h, app, sid, query, body):
    return 202, app.sessions.queue_prompt(sid, body.get("id"), body.get("text"))


def interrupt(h, app, sid, query, body):
    app.sessions.interrupt(sid)
    return 202, {}


def resume(h, app, sid, query, body):
    app.sessions.resume(sid)
    return 202, {"session": session_object(app.db.get("sessions", sid))}


def terminal(h, app, sid, query, body):
    return 200, {"text": app.sessions.terminal(sid)}


def _finish_transfer(app, tid: str) -> None:
    try:
        app.transfer.finish(tid)
    except BaseException:
        log.exception("transfer %s stopped partway; the journal finishes it when the host next starts", tid)
    finally:
        app.db.close()


def post_transfer(h, app, query, body):
    started = app.transfer.begin(_text(body, "plan", required=True))
    threading.Thread(target=_finish_transfer, args=(app, started["id"]), name="relay-transfer", daemon=True).start()
    return 202, {"transfer": started}


def answer_request(h, app, rid, query, body):
    request = app.db.get("requests", rid)
    if request is None:
        raise HostError("There's no such request.", 404)
    if request.get("status") != "open":
        raise HostError("This request isn't open any more.", 409)
    kind, answers, behavior = request.get("kind"), body.get("answers"), body.get("behavior")
    if answers is not None:
        if kind != "question" or not isinstance(answers, list) or not answers or \
                not all(isinstance(a, str) for a in answers):
            raise HostError("Only a question takes answers: the labels picked, one per question.", 400)
        decision, shown = {"answers": answers}, "allow"
    elif behavior in ("allow", "deny"):
        if kind == "question" and behavior == "allow":
            raise HostError("A question takes answers, or deny.", 400)
        decision, shown = {"behavior": behavior}, behavior
        message = body.get("message")
        if behavior == "deny" and isinstance(message, str) and message.strip():
            decision["message"] = message.strip()[:2000]
    else:
        raise HostError("Answer with behavior allow or deny, or with answers.", 400)
    with app.db.transaction():
        if app.db.get("requests", rid).get("status") != "open":
            raise HostError("This request isn't open any more.", 409)
        write_decision(app.cfg, rid, decision)
        app.db.upsert("requests", {"id": rid, "status": "answered", "answer": decision, "answered": time.time()})
        app.db.add_event(request.get("session"), "request.answered",
                         {"id": rid, "behavior": shown, "answers": answers, "status": "answered"})
        session = app.db.get("sessions", request.get("session"))
        if session and session.get("state") == "needs_you" and not open_requests(app.db, session["id"]):
            set_state(app.db, session["id"], "running")
    return 200, {"id": rid, "status": "answered"}


def add_plan(h, app, query, body):
    label = _text(body, "label") or ""
    plan_id = _text(body, "id")  # optional: without one, the mini picks the next free letter
    if plan_id is None:
        plan_id = app.plans.create(label)
    else:
        app.plans.add(plan_id, label)
    url = app.plans.signin_start(plan_id)
    return 201, {"plan": app.plans.plan_object(app.plans.require(plan_id)), "signin": {"url": url}}


def plan_code(h, app, plan_id, query, body):
    status = app.plans.signin_code(plan_id, _text(body, "code", required=True))
    return 200, {"plan": status["plan"]}


def add_folder(h, app, query, body):
    folder = app.folders.add(_text(body, "path", required=True), _text(body, "spawn") or "same-dir")
    app.servers.start(folder["name"])
    return 201, {"folder": next(f for f in app.servers.states() if f["name"] == folder["name"])}


def remove_folder(h, app, name, query, body):
    folder = app.folders.get(name)
    if folder is None:
        raise HostError("There's no such folder.", 404)
    with app.servers.lock:  # so the daemon's check can't start the server again between the stop and the removal
        if not app.servers.stop(name):
            raise HostError(f"The server for {name} wouldn't stop. Try again.", 409)
        served = [row["path"] for row in app.folders.rows()]
        app.folders.remove(name)
    app.sessions.rest_folder(folder["path"], served)  # its chats ended with its server: each comes back by hand
    return 200, {}


def dismiss_notice(h, app, seq, query, body):
    app.sessions.dismiss(int(seq))
    return 200, {}


def projects(h, app, query, body):
    root = Path(app.cfg.projects_root)
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        entries = []
    found = [{"name": p.name, "path": str(p)} for p in entries if not p.name.startswith(".") and p.is_dir()]
    return 200, {"root": str(root), "projects": found}


def doctor(h, app, query, body):
    from Host.daemon import doctor as checks
    return 200, {"checks": checks(app)}


ROUTES = [(method, re.compile(pattern), handler) for method, pattern, handler in (
    ("GET", r"/v1/state", state),
    ("GET", r"/v1/events", events),
    ("GET", rf"/v1/sessions/{ID}/timeline", timeline),
    ("POST", r"/v1/sessions", create_session),
    ("POST", rf"/v1/sessions/{ID}/prompts", post_prompt),
    ("POST", rf"/v1/sessions/{ID}/interrupt", interrupt),
    ("POST", rf"/v1/sessions/{ID}/resume", resume),
    ("GET", rf"/v1/sessions/{ID}/terminal", terminal),
    ("POST", r"/v1/transfer", post_transfer),
    ("POST", rf"/v1/requests/{ID}", answer_request),
    ("POST", r"/v1/plans", add_plan),
    ("POST", rf"/v1/plans/{ID}/code", plan_code),
    ("POST", r"/v1/folders", add_folder),
    ("DELETE", rf"/v1/folders/{NAME}", remove_folder),
    ("DELETE", r"/v1/notices/(\d+)", dismiss_notice),
    ("GET", r"/v1/projects", projects),
    ("GET", r"/v1/doctor", doctor),
)]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "RelayHost/" + VERSION
    timeout = 120  # a client that goes quiet mid-request gives its thread back

    def log_message(self, format, *args):  # never the headers, so never a token
        log.debug("api: " + format, *args)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def _authorized(self) -> bool:
        scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        db = self.server.app.db
        rows = db.rows("devices", "token_hash = ?", (digest,))
        if not rows or not hmac.compare_digest(rows[0]["token_hash"], digest):
            return False
        now = time.time()
        if not rows[0].get("last_seen") or now - rows[0]["last_seen"] > LAST_SEEN_EVERY:
            db.upsert("devices", {"id": rows[0]["id"], "last_seen": now})
        return True

    def _body(self) -> dict:
        length = self.headers.get("Content-Length")
        if length is None:
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                raise HostError("Send the body with a Content-Length.", 411)
            return {}
        try:
            size = int(length)
        except ValueError:
            self.close_connection = True
            raise HostError("Content-Length is a number.", 400) from None
        if size < 0 or size > MAX_BODY:
            self.close_connection = True
            raise HostError("That request is too big.", 413)
        raw = self.rfile.read(size) if size else b""
        if not raw.strip():
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HostError("The body isn't valid JSON.", 400) from None
        if not isinstance(value, dict):
            raise HostError("The body is a JSON object.", 400)
        return value

    def _send(self, status: int, payload) -> None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method: str) -> None:
        app = self.server.app
        try:
            url = urlsplit(self.path)
            if not self._authorized():
                self.close_connection = True  # an unauthorized body is never read
                self._send(401, {"error": "unauthorized"})
                return
            matches = [(m, handler, found.groups()) for m, pattern, handler in ROUTES
                       for found in [pattern.fullmatch(url.path)] if found]
            chosen = next(((handler, groups) for m, handler, groups in matches if m == method), None)
            if chosen is None:
                self.close_connection = True
                self._send(405 if matches else 404, {"error": "There's no such route." if not matches else
                                                     f"{url.path} doesn't take {method}."})
                return
            body = self._body() if method == "POST" else {}
            handler, groups = chosen
            result = handler(self, app, *map(unquote, groups), query=parse_qs(url.query), body=body)
            if result is not None:
                self._send(*result)
        except HostError as error:
            self._send(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):  # 3.9: socket.timeout isn't TimeoutError
            self.close_connection = True
        except Exception:
            log.exception("api: %s %s failed", method, urlsplit(self.path).path)
            self.close_connection = True
            try:
                self._send(500, {"error": "Relay Host hit an unexpected error. Its log has the details."})
            except OSError:
                pass
        finally:
            app.db.close()  # this thread's connection; the next request on it opens a fresh one
