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

from Host import VERSION, HostError, access, settings
from Host.db import LIVE_SQL, session_object

log = logging.getLogger("relay.host")

MAX_BODY = 4 * 1024 * 1024
PROJECTS_LIMIT = 500  # folders listed at most, so a folder that holds thousands stays one quick answer
LAST_SEEN_EVERY = 60.0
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


def frame(event: dict) -> bytes:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n".encode("utf-8")


# Routes

def state(h, app, query, body):
    with app.db.snapshot():  # one moment: lastSeq matches what's drawn, and the stream resumes after it
        last = app.db.last_seq()
        plans = app.plans.objects()
        claude = app.updater.status()
        folders = app.servers.states()
        notices = app.sessions.notices()  # what a screen that wasn't connected then still needs to hear
        transfer = app.transfer.under_way()
        chosen = settings.current(app.db)
        # The chats whose program runs, for a screen to know their titles and states: a chat that finishes after it
        # connects is told by session.state alone.
        sessions = [session_object(row) for row in
                    app.db.rows("sessions", f"archived = 0 AND {LIVE_SQL}", order="created")]
    this_mac = access.machine()
    return 200, {"plans": plans, "folders": folders, "lastSeq": last,
                 "host": {"version": VERSION, "claudeVersion": claude["version"], "name": this_mac["name"],
                          "model": this_mac["model"]},
                 "claude": claude, "notices": notices, "transfer": transfer, "settings": chosen, "sessions": sessions}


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


def _finish_transfer(app, tid: str) -> None:
    try:
        app.transfer.finish(tid)
    except BaseException:
        log.exception("transfer %s stopped partway; Relay Host's next check of its servers finishes its journal", tid)
    finally:
        app.db.close()


def post_transfer(h, app, query, body):
    started = app.transfer.begin(_text(body, "plan", required=True))
    threading.Thread(target=_finish_transfer, args=(app, started["id"]), name="relay-transfer", daemon=True).start()
    return 202, {"transfer": started}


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


def rename_plan(h, app, plan_id, query, body):
    return 200, {"plan": app.plans.rename(plan_id, body.get("label"))}


def remove_plan(h, app, plan_id, query, body):
    if app.transfer.under_way() is not None:
        raise HostError("A move is under way. Remove the account once it's done.", 409)
    app.plans.remove(plan_id)
    return 200, {}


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


def restart(h, app, query, body):
    """Restart now, on the warning that asks it (HostApp._ask): the restart that waits on work under way goes at the
    daemon's next check, over that work."""
    app.restart_now()
    return 202, {}


def dismiss_notice(h, app, seq, query, body):
    app.sessions.dismiss(int(seq))
    return 200, {}


def projects(h, app, query, body):
    """The folders in the projects folder, or in ?path=, which Add folder offers, and the folder above it."""
    asked = (query.get("path") or [None])[0]
    if asked:
        root = Path(os.path.expanduser(asked))
        if not root.is_absolute():
            raise HostError("path is a full path, such as ~/Code or /Users/you/Code.", 400)
        if not root.is_dir():
            raise HostError(f"There's no folder at {asked}.", 404)
    else:
        root = app.cfg.projects_home()
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        entries = []
    found = [{"name": p.name, "path": str(p)} for p in entries if not p.name.startswith(".") and p.is_dir()]
    parent = str(root.parent) if root.parent != root else None
    return 200, {"root": str(root), "projects": found[:PROJECTS_LIMIT], "parent": parent}


def settings_route(h, app, query, body):
    before = settings.current(app.db)
    chosen = settings.change(app.db, body)
    app.awake.sync()  # at once, not at the loop's next check
    if chosen["approvals"] != before["approvals"]:
        # Every server and chat window starts again on the settings file that goes with it, chats carried: on a
        # thread of its own, as a relaunch waits for programs to stop (HostApp.keep_settings).
        threading.Thread(target=_keep_settings, args=(app,), name="relay-settings", daemon=True).start()
    return 200, {"settings": chosen}


def _keep_settings(app) -> None:
    try:
        app.keep_settings(asked=True)  # Charles confirmed the change, which starts everything again at once
    except BaseException:
        log.exception("couldn't start the folders again for the approvals setting; Relay Host's next start does")
    finally:
        app.db.close()


def pairings_route(h, app, query, body):
    """A one-time pairing link for another Mac, with this Mac's tailnet address once Tailscale publishes the API."""
    reach = access.status(app.cfg.api_port)
    address = reach["address"] if reach["state"] == "on" else None
    pairing = app.pairings.create(address, access.machine()["name"])
    return 201, {"pairing": pairing, "access": reach}


def pair(h, app, query, body):
    """The route that needs no token: a pairing link's code, exchanged once for a device token."""
    paired = app.pairings.redeem(body.get("code"), body.get("device"))
    this_mac = access.machine()
    return 201, dict(paired, host={"name": this_mac["name"], "model": this_mac["model"]})


def devices(h, app, query, body):
    return 200, {"devices": app.pairings.devices(), "you": h.device}


def forget_device(h, app, device_id, query, body):
    app.pairings.forget(device_id, asking=h.device)
    return 200, {}


def access_route(h, app, query, body):
    return 200, {"access": access.status(app.cfg.api_port)}


def enable_access(h, app, query, body):
    return 200, {"access": access.enable(app.cfg.api_port)}


def doctor(h, app, query, body):
    from Host.daemon import doctor as checks
    return 200, {"checks": checks(app)}


ROUTES = [(method, re.compile(pattern), handler) for method, pattern, handler in (
    ("GET", r"/v1/state", state),
    ("GET", r"/v1/events", events),
    ("POST", r"/v1/transfer", post_transfer),
    ("POST", r"/v1/plans", add_plan),
    ("POST", rf"/v1/plans/{ID}/code", plan_code),
    ("PATCH", rf"/v1/plans/{ID}", rename_plan),
    ("DELETE", rf"/v1/plans/{ID}", remove_plan),
    ("POST", r"/v1/folders", add_folder),
    ("DELETE", rf"/v1/folders/{NAME}", remove_folder),
    ("DELETE", r"/v1/notices/(\d+)", dismiss_notice),
    ("POST", r"/v1/restart", restart),
    ("GET", r"/v1/projects", projects),
    ("GET", r"/v1/doctor", doctor),
    ("POST", r"/v1/settings", settings_route),
    ("POST", r"/v1/pairings", pairings_route),
    ("POST", r"/v1/pair", pair),
    ("GET", r"/v1/devices", devices),
    ("DELETE", rf"/v1/devices/{ID}", forget_device),
    ("GET", r"/v1/access", access_route),
    ("POST", r"/v1/access", enable_access),
)]
# The one route that needs no token: a pairing link's code is what it checks.
PUBLIC = {pair}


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

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")

    device = None  # the paired device asking, once _authorized has found it

    def _authorized(self) -> bool:
        self.device = None
        scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        db = self.server.app.db
        rows = db.rows("devices", "token_hash = ?", (digest,))
        if not rows or not hmac.compare_digest(rows[0]["token_hash"], digest):
            return False
        self.device = rows[0]["id"]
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
            matches = [(m, handler, found.groups()) for m, pattern, handler in ROUTES
                       for found in [pattern.fullmatch(url.path)] if found]
            chosen = next(((handler, groups) for m, handler, groups in matches if m == method), None)
            public = chosen is not None and chosen[0] in PUBLIC
            if not public and not self._authorized():
                self.close_connection = True  # an unauthorized body is never read
                self._send(401, {"error": "unauthorized"})
                return
            if chosen is None:
                self.close_connection = True
                self._send(405 if matches else 404, {"error": "There's no such route." if not matches else
                                                     f"{url.path} doesn't take {method}."})
                return
            body = self._body() if method in ("POST", "PATCH") else {}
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
