"""Private, bounded browser MCP workers whose lifetime outlasts a Claude SDK.

The frontend is a byte bridge. A worker owns exactly one upstream MCP connection
and one verified conversation (or one provisional connection until verified).
No browser contents, tool results, definitions, or credentials enter metadata.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import uuid

import tool_proxy as p


PROTOCOL = 1
MAX_WORKERS = 32
MAX_PEERS = 8
CONNECT_TIMEOUT = 8.0
HANDSHAKE_TIMEOUT = 5.0
EMPTY_IDLE_SECONDS = 60.0
CONTROL = "relayWorker"
GENERATION_ERROR = "The browser configuration changed. Its existing worker and tabs were kept. Release or migrate that worker explicitly before reconnecting."


def generation(configuration):
    value = {"protocol": PROTOCOL, "definition": configuration["upstream_definition"]}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def binding(root):
    return hashlib.sha256((str(Path(root).resolve()) + ":" + str(os.getuid())).encode()).hexdigest()


def locations(root, server):
    root, server = Path(root).resolve(), p._identifier(server)
    p._private_directory(root / "tools")
    p._private_directory(root / "tools" / "workers")
    directory = root / "tools" / "workers" / server
    p._private_directory(directory)
    # sockaddr_un.sun_path is only 104 bytes on macOS. Never place the socket
    # under a potentially long Desktop profile or workspace path.
    sockets = Path("/tmp") / ("relay-" + str(os.getuid()) + "-" + binding(root)[:16])
    p._private_directory(sockets)
    return directory, sockets


def valid_context(value):
    try:
        prefix, identity = value.split(":", 1)
        return prefix in {"session", "connection"} and str(uuid.UUID(identity)) == identity
    except (ValueError, TypeError, AttributeError):
        return False


def _metadata(directory, worker_id):
    if not isinstance(worker_id, str) or not re.fullmatch(r"[a-f0-9]{32}", worker_id):
        raise p.ProxyError("The browser worker identity is invalid.")
    return p._read_json(directory / (worker_id + ".json"), 64 * 1024)


def _live(metadata, table):
    return isinstance(metadata, dict) and p.runtime_live(metadata.get("process"), table)


def _prune_dead(directory, metadata, root, table):
    """Only stale private files, never processes, are eligible for pruning."""
    if not isinstance(metadata, dict) or _live(metadata, table) or metadata.get("process", {}).get("pid") in table:
        return
    _, sockets = locations(root, metadata.get("server"))
    expected = sockets / (metadata.get("id", "") + ".sock")
    if (metadata.get("rootBinding") != binding(root) or metadata.get("uid") != os.getuid() or
            metadata.get("socket") != str(expected)):
        raise p.ProxyError("The stale browser worker binding could not be verified.")
    expected.unlink(missing_ok=True)
    (directory / (metadata["id"] + ".json")).unlink(missing_ok=True)


def _index(directory):
    value = p._read_json(directory / "index.json", 128 * 1024, {"version": 1, "contexts": {}})
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("contexts"), dict):
        raise p.ProxyError("The browser worker registry is unavailable.")
    if len(value["contexts"]) > MAX_WORKERS or any(not valid_context(key) for key in value["contexts"]):
        raise p.ProxyError("The browser worker registry is invalid.")
    ended = value.setdefault("ended", {})
    if not isinstance(ended, dict) or len(ended) > MAX_WORKERS or any(not valid_context(key) for key in ended):
        raise p.ProxyError("The browser worker recovery registry is invalid.")
    return value


def _lock(directory):
    return p._private_file(directory / "registry.lock")


def _runtime_self():
    table = p.process_table()
    value = p._runtime(dict(table.get(os.getpid(), {}), pid=os.getpid()))
    if not value:
        raise p.ProxyError("The local browser process could not be verified.")
    return value


def _send(sock, message):
    frame = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(frame) > p.MAX_LINE:
        raise p.ProxyError("The browser worker handshake exceeded its limit.")
    sock.sendall(frame)


def _receive(sock):
    raw = bytearray()
    while b"\n" not in raw:
        chunk = sock.recv(1)
        if not chunk:
            raise p.ProxyError("The browser worker connection ended.")
        raw.extend(chunk)
        if len(raw) > 64 * 1024:
            raise p.ProxyError("The browser worker handshake exceeded its limit.")
    value = p._loads(raw)
    if not isinstance(value, dict):
        raise p.ProxyError("The browser worker handshake is invalid.")
    return value


def _socket(metadata, root, configuration=None):
    _, sockets = locations(root, metadata.get("server"))
    expected = sockets / (metadata["id"] + ".sock")
    if (metadata.get("protocol") != PROTOCOL or metadata.get("rootBinding") != binding(root) or
            metadata.get("uid") != os.getuid() or metadata.get("socket") != str(expected)):
        raise p.ProxyError("The browser worker binding could not be verified.")
    if configuration is not None and metadata.get("generation") != generation(configuration):
        raise p.ProxyError(GENERATION_ERROR)
    info = expected.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise p.ProxyError("The private browser socket could not be verified.")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(HANDSHAKE_TIMEOUT)
    try:
        sock.connect(str(expected))
        return sock
    except Exception:
        sock.close()
        raise


def _worker_environment(environment):
    # Detached browser workers must not retain the launching Claude account's
    # implicit authentication environment. Explicit upstream env remains in the
    # registry and is loaded privately by the worker itself.
    return {key: value for key, value in environment.items() if not key.startswith(("CLAUDE", "ANTHROPIC", "RELAY_"))}


def connect(configuration, context, identity=None, resumed=None):
    """Find or start an exactly bound worker; never replace a live generation."""
    root, server = configuration["root"], configuration["server"]
    if not valid_context(context):
        raise p.ProxyError("The browser conversation identity is invalid.")
    directory, sockets = locations(root, server)
    descriptor = _lock(directory)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        registry, table = _index(directory), p.process_table()
        previous_worker = registry["contexts"].get(context)
        previous_metadata = _metadata(directory, previous_worker) if previous_worker else None
        for key, candidate in list(registry["contexts"].items()):
            value = _metadata(directory, candidate)
            if key == context and isinstance(value, dict) and not _live(value, table) and value.get("process", {}).get("pid") in table:
                raise p.ProxyError("The browser worker process identity changed. Its existing state was kept; review that worker before reconnecting.")
            if not _live(value, table):
                registry["contexts"].pop(key, None)
                _prune_dead(directory, value, root, table)
        worker_id = registry["contexts"].get(context)
        metadata = _metadata(directory, worker_id) if worker_id else None
        if metadata and not _live(metadata, table):
            registry["contexts"].pop(context, None)
            metadata = None
        live_metadata = []
        for path in directory.glob("*.json"):
            if path.name != "index.json":
                value = p._read_json(path, 64 * 1024)
                if _live(value, table):
                    live_metadata.append(value)
        if metadata is None:
            matches = [value for value in live_metadata if value.get("context") == context]
            if len(matches) > 1:
                raise p.ProxyError("More than one browser worker claims this conversation. Existing workers were kept.")
            if matches:
                metadata, worker_id = matches[0], matches[0]["id"]
                registry["contexts"][context] = worker_id
            elif context.startswith("session:"):
                claims = p._read_json(Path(root) / "tools" / "browser" / (server + ".json"), missing={})
                leases = claims.get("contexts", {}).get(context, {}).get("leases", [])
                if any(value.get("process") in leases for value in live_metadata):
                    raise p.ProxyError("The browser worker's portable mapping needs recovery. Its existing state was kept.")
        if metadata and metadata.get("generation") != generation(configuration):
            raise p.ProxyError(GENERATION_ERROR)
        if metadata is None:
            if len(live_metadata) >= MAX_WORKERS:
                raise p.ProxyError("The browser worker limit was reached. Existing workers and tabs were kept; release an unused worker first.")
            worker_id = uuid.uuid4().hex
            child = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "--root", str(root),
                "--account", configuration["account"]["id"], "--server", server, "--worker", worker_id,
                "--context", context], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
                env=_worker_environment(configuration["environment"]))
            table = p.process_table()
            process = p._runtime(dict(table.get(child.pid, {}), pid=child.pid))
            if process is None:
                raise p.ProxyError("The new browser worker process could not be verified.")
            metadata = {"version": 1, "protocol": PROTOCOL, "id": worker_id, "context": context,
                "server": server, "rootBinding": binding(root), "uid": os.getuid(), "generation": generation(configuration),
                "process": process, "socket": str(sockets / (worker_id + ".sock")), "createdAt": time.time(), "ready": False,
                "recoveredAfterExit": bool(registry["ended"].pop(context, None) or previous_metadata)}
            p._atomic_json(directory / (worker_id + ".json"), metadata)
            registry["contexts"][context] = worker_id
        p._atomic_json(directory / "index.json", registry)
    finally:
        os.close(descriptor)
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while True:
        metadata = _metadata(directory, worker_id)
        if metadata.get("ready"):
            break
        if time.monotonic() >= deadline or not _live(metadata, p.process_table()):
            raise p.ProxyError("The browser worker could not become ready. Its existing resources were kept.")
        time.sleep(0.025)
    sock = _socket(metadata, root, configuration)
    try:
        nonce = uuid.uuid4().hex
        _send(sock, {CONTROL: "attach", "protocol": PROTOCOL, "rootBinding": binding(root), "uid": os.getuid(),
            "generation": generation(configuration), "context": context, "account": configuration["account"]["id"],
            "identity": identity or _runtime_self(), "nonce": nonce, "resumed": resumed})
        response = _receive(sock)
        if response.get(CONTROL) == "error":
            raise p.ProxyError(response.get("message") if response.get("message") == GENERATION_ERROR else
                "The browser worker could not verify this conversation.")
        if (response.get(CONTROL) != "attached" or response.get("nonce") != nonce or
                response.get("id") != worker_id or response.get("process") != metadata["process"] or
                response.get("generation") != generation(configuration) or response.get("rootBinding") != binding(root)):
            raise p.ProxyError("The browser worker handshake did not match its private binding.")
        sock.setblocking(False)
        return sock
    except Exception:
        sock.close()
        raise


def run_frontend(configuration, input_fd, output_fd):
    """Only this small bridge is a child of the replaceable Claude SDK."""
    evidence = p.resolve_provenance(configuration["account"], configuration["environment"])
    context = "session:" + evidence["sessionId"] if evidence else "connection:" + str(uuid.uuid4())
    sock, previous, flags = None, {}, {}
    stop = [False]
    try:
        sock = connect(configuration, context)
        for descriptor in (input_fd, output_fd, sock.fileno()):
            flags[descriptor] = fcntl.fcntl(descriptor, fcntl.F_GETFL)
            os.set_blocking(descriptor, False)
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, lambda _signal, _frame: stop.__setitem__(0, True))
        to_worker, to_client = bytearray(), bytearray()
        input_open, worker_open = True, True
        while not stop[0]:
            readers = ([input_fd] if input_open else []) + ([sock.fileno()] if worker_open else [])
            writers = ([sock.fileno()] if to_worker else []) + ([output_fd] if to_client else [])
            ready, writable, _ = select.select(readers, writers, [], 0.05)
            for descriptor in ready:
                data = os.read(descriptor, 64 * 1024)
                if not data:
                    if descriptor == input_fd:
                        return 0  # Detach; the worker, MCP child, and browser remain alive.
                    worker_open = False
                elif descriptor == input_fd:
                    to_worker.extend(data)
                else:
                    to_client.extend(data)
            if len(to_worker) > p.MAX_BUFFER or len(to_client) > p.MAX_BUFFER:
                raise p.ProxyError("The browser bridge exceeded its buffer limit.")
            for descriptor in writable:
                buffer = to_worker if descriptor == sock.fileno() else to_client
                try:
                    written = os.write(descriptor, buffer)
                    del buffer[:written]
                except BlockingIOError:
                    pass
            if not worker_open and not to_client:
                return 1
        return 0
    except Exception as error:
        # No upstream exceptions, definitions, environment, or page data in logs.
        message = GENERATION_ERROR if isinstance(error, p.ProxyError) and str(error) == GENERATION_ERROR else "Relay could not connect the durable browser worker. Check its private worker status."
        os.write(2, (message + "\n").encode())
        return 1
    finally:
        if sock:
            sock.close()
        for descriptor, value in flags.items():
            try:
                fcntl.fcntl(descriptor, fcntl.F_SETFL, value)
            except OSError:
                pass
        for signum, handler in previous.items():
            signal.signal(signum, handler)


class Peer:
    def __init__(self, sock):
        self.socket, self.lines, self.output = sock, bytearray(), p.WriteBuffer()
        self.id, self.account, self.identity = uuid.uuid4().hex, None, None
        self.attached, self.closed = False, False
        self.deadline = time.monotonic() + HANDSHAKE_TIMEOUT
        self.forward, self.forward_lines, self.forward_output = None, bytearray(), p.WriteBuffer()


class Worker(p.MCPProxy):
    def __init__(self, configuration, metadata):
        # The worker itself owns coordination. It uses the existing tested MCP
        # request engine, not a second independently writing protocol thread.
        base = dict(configuration, policy="serial")
        super().__init__(base, input_fd=0, output_fd=1)
        self.configuration = configuration
        self.metadata = metadata
        self.directory, _ = locations(configuration["root"], configuration["server"])
        self.peers, self.route, self.route_id = [], None, None
        self.last_peer = None
        self.context = None
        self.activity = 0
        self.init_result, self.init_hash, self.init_waiters = None, None, []
        self.server_routes = {}
        self.acceptor = None
        self.retired_empty = False
        self.clean_release = False
        self.unused_since = None

    def _emit(self, value):
        peer = self.route
        if peer and not peer.closed:
            if self.route_id is not None:
                value = dict(value, id=self.route_id[0])
            peer.output.append(value)

    def _forward(self, value):
        if value.get("method") == "tools/call":
            self.activity += 1
            if self.activity == 1:
                self.metadata["used"] = True
                p._atomic_json(self.directory / (self.metadata["id"] + ".json"), self.metadata)
        super()._forward(value)

    def _configuration_for(self, peer):
        configuration = p.load_configuration(self.configuration["root"], peer.account, self.configuration["server"], environ={})
        if generation(configuration) != self.metadata["generation"]:
            raise p.ProxyError(GENERATION_ERROR)
        return configuration

    def _evidence(self, peer):
        configuration = self._configuration_for(peer)
        table = p.process_table()
        if not p.runtime_live(peer.identity, table):
            raise p.ProxyError("The browser frontend process changed.")
        parent = table[peer.identity["pid"]]["ppid"]
        return p.resolve_provenance(configuration["account"], table=table, parent_pid=parent)

    def _claims(self):
        if self.context is None:
            return []
        state = p._read_json(self.context.path, missing={"claims": {}})
        return [tab for tab, owner in state.get("claims", {}).items() if owner == self.context.key]

    def _attach(self, peer, message):
        if (message.get(CONTROL) != "attach" or message.get("protocol") != PROTOCOL or
                message.get("rootBinding") != binding(self.configuration["root"]) or message.get("uid") != os.getuid() or
                message.get("generation") != self.metadata["generation"] or
                message.get("context") != self.metadata["context"]):
            raise p.ProxyError("The browser frontend binding did not match.")
        peer.account, peer.identity = p._identifier(message.get("account")), p._runtime(message.get("identity"))
        evidence = self._evidence(peer)
        if self.metadata["context"].startswith("session:"):
            if not evidence or self.metadata["context"] != "session:" + evidence["sessionId"]:
                raise p.ProxyError("The browser conversation ancestry did not match.")
        elif any(item.attached and not item.closed for item in self.peers if item is not peer):
            raise p.ProxyError("An unverified browser connection cannot be shared.")
        if message.get("resumed") and message["resumed"] != self.init_hash:
            raise p.ProxyError("The browser MCP initialization is incompatible.")
        if self.context is None:
            portable_evidence = evidence if self.metadata["context"].startswith("session:") else None
            self.context = p.BrowserContext(self.configuration["root"], self.configuration["server"], portable_evidence)
            # Until independently verified, use the one provisional key supplied
            # by this exact live frontend, not another random context instance.
            if not portable_evidence:
                self.context.key = self.metadata["context"]
        elif evidence and self.context.portable:
            # Refresh evidence for the same immutable UUID, never rebind it.
            self.context.provenance = evidence
        self.context.perform(p.CONTEXT_TOOL, {})
        peer.attached = True
        peer.output.append({CONTROL: "attached", "id": self.metadata["id"], "process": self.metadata["process"],
            "generation": self.metadata["generation"], "rootBinding": self.metadata["rootBinding"], "nonce": message.get("nonce")})

    def _upgrade(self, peer):
        if self.context is None:
            return False
        evidence = self._evidence(peer)
        if self.context.portable:
            if not evidence or "session:" + evidence["sessionId"] != self.context.key:
                raise p.ProxyError("This browser frontend no longer has verified ancestry for the worker's conversation. Its existing worker and tabs were kept.")
            self.context.provenance = evidence
            return False
        if not evidence:
            return False
        destination = "session:" + evidence["sessionId"]
        descriptor = _lock(self.directory)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            registry = _index(self.directory)
            other_id = registry["contexts"].get(destination)
            other = _metadata(self.directory, other_id) if other_id else None
            if other and _live(other, p.process_table()) and other_id != self.metadata["id"]:
                if other.get("generation") != self.metadata["generation"]:
                    raise p.ProxyError(GENERATION_ERROR)
                if self.activity or self.client_pending or self._claims():
                    raise p.ProxyError("This unverified browser connection already has state. Its worker and tabs were kept; it cannot replace another verified conversation worker.")
                # A destination SDK can initialize MCP before its runtime UUID is
                # written. An unused provisional backend can bridge to the real
                # worker without replacing that conversation's connection.
                configuration = self._configuration_for(peer)
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                peer.forward = connect(configuration, destination, identity=peer.identity, resumed=self.init_hash)
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                registry = _index(self.directory)
                registry["contexts"].pop(self.metadata["context"], None)
                p._atomic_json(self.directory / "index.json", registry)
                self.retired_empty = True
                self._stop_child()
                self.child.stdin.close()
                self.child.stdout.close()
                return True
            if not self.context.upgrade(evidence):
                return False
            registry["contexts"].pop(self.metadata["context"], None)
            registry["contexts"][destination] = self.metadata["id"]
            self.metadata["context"] = destination
            p._atomic_json(self.directory / (self.metadata["id"] + ".json"), self.metadata)
            p._atomic_json(self.directory / "index.json", registry)
            return False
        finally:
            os.close(descriptor)

    def _accept_message(self, peer, message):
        self.route, self.route_id = peer, None
        if not peer.attached:
            if message.get(CONTROL) == "release":
                if (message.get("rootBinding") != binding(self.configuration["root"]) or
                        message.get("generation") != self.metadata["generation"] or self.client_pending or
                        any(item.attached and not item.closed for item in self.peers) or
                        (self._claims() and message.get("discardOwnedTabs") is not True)):
                    raise p.ProxyError("This browser worker still has attached clients, pending work, or owned tabs.")
                peer.output.append({CONTROL: "released"})
                if self._claims():
                    self.context.perform(p.TABS_TOOL, {"action": "release", "targetIds": self._claims()})
                self.clean_release = True
                self.stop_requested = True
                return
            self._attach(peer, message)
            return
        if peer.forward:
            peer.forward_output.append(message)
            return
        self.last_peer = peer
        method = message.get("method")
        # A configuration update may reject new work, but must never prevent
        # cancellation or a response needed to finish an already running call.
        if method == "notifications/cancelled":
            params = message.get("params", {})
            internal = self._internal_id(peer, params.get("requestId"))
            self.route_id = [params.get("requestId")]
            super().client_message(dict(message, params=dict(params, requestId=internal)))
            return
        if method is None and "id" in message:
            route = self.server_routes.pop((peer.id, p._request_key(message["id"])), None)
            if route is not None:
                super().client_message(dict(message, id=route["upstreamId"]))
            return
        try:
            if "id" in message and self._upgrade(peer):
                peer.forward_output.append(message)
                return
            if "id" in message:
                self._configuration_for(peer)
        except p.ProxyError as error:
            if "id" in message and message.get("method") is not None:
                peer.output.append(p._error(message["id"], -32000, str(error)))
            return
        if method == "initialize" and "id" in message:
            params = message.get("params", {})
            digest = hashlib.sha256(json.dumps({key: params.get(key) for key in ("protocolVersion", "capabilities")},
                sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if self.init_hash is not None and digest != self.init_hash:
                peer.output.append(p._error(message["id"], -32602, "This browser worker negotiated a different MCP protocol or client capability set."))
                return
            if self.init_result is not None:
                peer.output.append(dict(self.init_result, id=message["id"]))
                return
            if self.init_hash is not None:
                if len(self.init_waiters) >= p.MAX_PENDING:
                    peer.output.append(p._error(message["id"], -32000, "The browser worker has too many initialization requests."))
                    return
                self.init_waiters.append((peer, message["id"]))
                return
            self.init_hash = digest
        if method == "notifications/initialized" and self.metadata.get("initialized"):
            return
        if method == "notifications/initialized":
            self.metadata["initialized"] = True  # in-memory only
        external = message.get("id")
        if "id" in message:
            message = dict(message, id=self._internal_id(peer, external))
            self.route_id = [external]
        self.last_peer = peer
        super().client_message(message)
        if "id" in message:
            request = self.client_pending.get(p._request_key(message["id"]))
            if request:
                request.update(peer=peer, externalId=external)

    @staticmethod
    def _internal_id(peer, value):
        return "relay:" + peer.id + ":" + json.dumps([type(value).__name__, value], separators=(",", ":"))

    def _local_browser(self, request, params):
        self.route, self.route_id = request.get("peer"), [request.get("externalId")]
        # Context belongs to this worker; the daemon's live lease protects its
        # claims while every replaceable frontend is disconnected.
        try:
            result = self.context.perform(params["name"], params.get("arguments", {}))
            result.update(workerId=self.metadata["id"], workerAlive=True,
                recoveredAfterExit=self.metadata.get("recoveredAfterExit", False),
                upstreamSessionResets=self.metadata.get("upstreamSessionResets", 0))
            result["message"] = ("Aside lost a previous browser session. Its client reconnects on the next call. Verify remembered tab IDs and rebuild page handles; prior JavaScript state may be gone."
                if result["upstreamSessionResets"] else
                "The previous browser worker ended. Verify the remembered tabs; its page or JavaScript state may be gone."
                if result["recoveredAfterExit"] else
                "This conversation's browser connection is alive. Check or reattach its owned tab IDs before reusing handles."
                if result["portable"] else result["message"])
            value = {"content": [{"type": "text", "text": json.dumps(result, separators=(",", ":"))}],
                "structuredContent": result, "isError": False}
        except p.ProxyError as error:
            value = {"content": [{"type": "text", "text": str(error)}], "isError": True}
        self._emit({"jsonrpc": "2.0", "id": request["message"]["id"], "result": {
            **value}})
        self.client_pending.pop(request["key"], None)
        self._unlock()

    def _start_waiting(self):
        while not self.active and self.waiting:
            if not self._acquire():
                return
            request = self.waiting.popleft()
            self.active = request
            peer = request.get("peer")
            self.route, self.route_id = peer, [request.get("externalId")]
            try:
                if peer is None or peer.closed:
                    raise p.ProxyError("The browser frontend disconnected before its request could run.")
                evidence = self._evidence(peer)
                if self.context.portable and (not evidence or "session:" + evidence["sessionId"] != self.context.key):
                    raise p.ProxyError("This browser frontend no longer has verified ancestry for the worker's conversation. Its existing worker and tabs were kept.")
            except p.ProxyError as error:
                self._emit(p._error(request["message"]["id"], -32000, str(error)))
                self.client_pending.pop(request["key"], None)
                self._unlock()
                continue
            params = request["message"].get("params", {})
            if isinstance(params, dict) and params.get("name") in p.RESERVED_TOOLS:
                self._local_browser(request, params)
            else:
                self._forward(request["message"])
                request["sent"] = True

    def upstream_message(self, message):
        method = message.get("method")
        request = self.client_pending.get(p._request_key(message.get("id"))) if method is None and "id" in message else None
        params = request["message"].get("params", {}) if request else {}
        result = message.get("result")
        # Aside's transport catch clears its stale REPL ID before returning this
        # exact result. Code errors have an "Error:" prefix and may have already
        # changed a page. Never infer a reset from arbitrary page/tool output,
        # and never replay JavaScript after losing its execution context.
        if (request and request["message"].get("method") == "tools/call" and
                Path(self.configuration["argv"][0]).name.lower() == "aside" and
                isinstance(params, dict) and params.get("name") == "repl" and
                isinstance(result, dict) and set(result) == {"content", "isError"} and
                result.get("isError") is True and
                result.get("content") == [{"type":"text", "text":"REPL session not found"}]):
            self.metadata["upstreamSessionResets"] = self.metadata.get("upstreamSessionResets", 0) + 1
            p._atomic_json(self.directory / (self.metadata["id"] + ".json"), self.metadata)
            message = dict(message, result={"isError":True, "content":[{"type":"text", "text":
                "Aside's previous REPL session no longer exists. Its client will reconnect on the next call. "
                "Relay did not replay this request. Read relay_browser_context, verify remembered tab IDs "
                "with listBrowserTabs(), and rebuild handles before continuing; prior JavaScript state may be gone."}]})
        self.route = request.get("peer") if request else self.active.get("peer") if self.active else self.last_peer
        self.route_id = [request.get("externalId")] if request else None
        if method is not None and "id" in message:
            if self.route is None or self.route.closed:
                self._forward(p._error(message["id"], -32000, "The browser client disconnected."))
                return
            correlated = self.client_pending.get(p._request_key(message["id"]))
            wire_id = correlated["externalId"] if correlated and correlated.get("peer") is self.route else message["id"]
            self.server_routes[(self.route.id, p._request_key(wire_id))] = {"peer": self.route, "upstreamId": message["id"]}
            self.route_id = [wire_id]
        initialized = request and request["message"].get("method") == "initialize"
        super().upstream_message(message)
        if initialized:
            self.init_result = self._synchronous_capabilities(dict(message))
            for peer, request_id in self.init_waiters:
                if not peer.closed:
                    peer.output.append(dict(self.init_result, id=request_id))
            self.init_waiters.clear()

    def _disconnect(self, peer):
        if peer.closed:
            return
        peer.closed = True
        peer.socket.close()
        if peer.forward:
            peer.forward.close()
        for key, request in list(self.client_pending.items()):
            if request.get("peer") is not peer:
                continue
            if not request["sent"]:
                if request in self.waiting:
                    self.waiting.remove(request)
                self.client_pending.pop(key, None)
            else:
                self.route, self.route_id = peer, [request.get("externalId")]
                self._cancel({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": request["message"]["id"]}})
        for key, destination in list(self.server_routes.items()):
            if destination["peer"] is peer:
                request_id = destination["upstreamId"]
                self._forward(p._error(request_id, -32000, "The browser client disconnected."))
                self.server_routes.pop(key, None)
                self.server_pending.discard(p._request_key(request_id))

    def shutdown(self, respond=True):
        if self.stopped:
            return
        # Preserve routing of every outstanding request before the base engine
        # clears its correlation maps and releases its kernel call lock.
        for request in list(self.client_pending.values()):
            self.route, self.route_id = request.get("peer"), [request.get("externalId")]
            self._emit(p._error(request["message"]["id"], -32800 if "cancel_deadline" in request else -32000,
                "The browser request was cancelled." if "cancel_deadline" in request else "The browser worker connection ended. Reconnect and verify its tabs."))
        super().shutdown(respond=False)

    def _read_peer(self, peer, forward=False):
        sock = peer.forward if forward else peer.socket
        buffer = peer.forward_lines if forward else peer.lines
        raw = sock.recv(64 * 1024)
        if not raw:
            self._disconnect(peer)
            return
        buffer.extend(raw)
        while b"\n" in buffer:
            end = buffer.find(b"\n")
            if end + 1 > p.MAX_LINE:
                raise p.ProxyError("The browser MCP message exceeded its limit.")
            line = bytes(buffer[:end])
            del buffer[:end + 1]
            if not line.strip():
                continue
            try:
                message = p._loads(line)
                if not isinstance(message, dict):
                    raise ValueError()
            except (ValueError, UnicodeError, RecursionError):
                peer.output.append(p._error(None, -32700, "Expected one JSON-RPC object per line."))
                continue
            if forward:
                peer.output.append(message)
            else:
                self._accept_message(peer, message)
        if len(buffer) > p.MAX_LINE:
            raise p.ProxyError("The browser MCP message exceeded its limit.")

    def serve(self):
        old_signals = {}
        try:
            p._private_directory(self.configuration["root"] / "tools" / "locks")
            self.lock_fd = p._private_file(self.configuration["root"] / "tools" / "locks" / (self.configuration["server"] + ".lock"))
            environment = dict(self.configuration["environment"])
            if Path(self.configuration["argv"][0]).name.lower() == "aside":
                environment["ASIDE_MCP_REPL_IDLE_TIMEOUT_MS"] = "0"
            self.child = subprocess.Popen(self.configuration["argv"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=environment, bufsize=0, start_new_session=True)
            os.set_blocking(self.child.stdin.fileno(), False)
            os.set_blocking(self.child.stdout.fileno(), False)
            self.acceptor = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.acceptor.bind(self.metadata["socket"])
            os.chmod(self.metadata["socket"], 0o600)
            self.acceptor.listen(MAX_PEERS)
            self.acceptor.setblocking(False)
            self.metadata["ready"] = True
            p._atomic_json(self.directory / (self.metadata["id"] + ".json"), self.metadata)
            for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                old_signals[signum] = signal.getsignal(signum)
                signal.signal(signum, lambda _signal, _frame: setattr(self, "stop_requested", True))
            while True:
                if self.stop_requested or not self.configuration["root"].exists():
                    self.shutdown()
                if not self.stopped and not self.retired_empty:
                    if any(item.get("cancel_deadline", float("inf")) <= time.monotonic() for item in self.client_pending.values()):
                        self.shutdown()
                    else:
                        self._start_waiting()
                live_peers = [peer for peer in self.peers if not peer.closed]
                if not self.stopped and not self.retired_empty and not live_peers and not self.activity and not self._claims():
                    if self.unused_since is None:
                        self.unused_since = time.monotonic()
                    elif time.monotonic() - self.unused_since >= EMPTY_IDLE_SECONDS:
                        self.clean_release = True
                        self.shutdown()
                else:
                    self.unused_since = None
                if self.stopped and (not any(peer.output.frames for peer in live_peers) or time.monotonic() >= self.shutdown_deadline):
                    break
                if self.retired_empty and not live_peers:
                    break
                readers = [] if self.stopped else [self.acceptor]
                if not self.stopped and not self.retired_empty:
                    readers.append(self.child.stdout)
                writers = []
                if not self.stopped and not self.retired_empty and self.to_child.frames:
                    writers.append(self.child.stdin)
                for peer in live_peers:
                    # Never add a socket to a select list and then close it.
                    # A half-attached peer must not terminate the shared worker.
                    if not peer.attached and time.monotonic() > peer.deadline:
                        self._disconnect(peer)
                        continue
                    if not self.stopped:
                        readers.append(peer.socket)
                        if peer.forward:
                            readers.append(peer.forward)
                    if peer.output.frames:
                        writers.append(peer.socket)
                    if peer.forward and peer.forward_output.frames:
                        writers.append(peer.forward)
                readable, writable, _ = select.select(readers, writers, [], 0.05)
                for stream in readable:
                    if stream is self.acceptor:
                        sock, _ = self.acceptor.accept()
                        sock.setblocking(False)
                        if len([peer for peer in self.peers if not peer.closed]) >= MAX_PEERS:
                            sock.close()
                        else:
                            self.peers.append(Peer(sock))
                    elif stream is self.child.stdout:
                        self._read(stream.fileno(), self.child_lines, upstream=True)
                    else:
                        peer = next((peer for peer in live_peers if stream in (peer.socket, peer.forward)), None)
                        if peer and not peer.closed:
                            try:
                                self._read_peer(peer, stream is peer.forward)
                            except Exception:
                                if not peer.attached:
                                    try:
                                        _send(peer.socket, {CONTROL: "error", "message": "The private browser binding was rejected."})
                                    except Exception:
                                        pass
                                self._disconnect(peer)
                for stream in writable:
                    try:
                        if stream is self.child.stdin:
                            self.to_child.flush(stream.fileno())
                        else:
                            peer = next((peer for peer in live_peers if stream in (peer.socket, peer.forward)), None)
                            if peer and not peer.closed:
                                (peer.forward_output if stream is peer.forward else peer.output).flush(stream.fileno())
                    except OSError:
                        if stream is self.child.stdin:
                            self.shutdown()
                        elif peer:
                            self._disconnect(peer)
                self.peers = [peer for peer in self.peers if not peer.closed]
                if not self.stopped and not self.retired_empty and self.child.poll() is not None:
                    while not self.stopped:
                        ready, _, _ = select.select([self.child.stdout], [], [], 0)
                        if not ready:
                            self.shutdown()
                            break
                        self._read(self.child.stdout.fileno(), self.child_lines, upstream=True)
            return 0
        except Exception:
            try:
                self.shutdown()
                for peer in self.peers:
                    if not peer.closed:
                        peer.output.flush(peer.socket.fileno())
            except Exception:
                pass
            return 1
        finally:
            try:
                self._stop_child()
            except Exception:
                pass
            if self.lock_fd is not None:
                os.close(self.lock_fd)
            for peer in self.peers:
                self._disconnect(peer)
            if self.acceptor:
                self.acceptor.close()
            if self.child:
                self.child.stdin.close()
                self.child.stdout.close()
            for signum, handler in old_signals.items():
                signal.signal(signum, handler)
            self._remove_metadata()

    def _remove_metadata(self):
        if not self.directory.exists():
            return
        descriptor = _lock(self.directory)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            value = _index(self.directory)
            value["contexts"] = {key: worker_id for key, worker_id in value["contexts"].items() if worker_id != self.metadata["id"]}
            if not self.clean_release and not self.retired_empty and self.metadata["context"].startswith("session:"):
                value["ended"][self.metadata["context"]] = {"workerId": self.metadata["id"], "generation": self.metadata["generation"]}
                while len(value["ended"]) > MAX_WORKERS:
                    value["ended"].pop(next(iter(value["ended"])))
            p._atomic_json(self.directory / "index.json", value)
            (self.directory / (self.metadata["id"] + ".json")).unlink(missing_ok=True)
            Path(self.metadata["socket"]).unlink(missing_ok=True)
        finally:
            os.close(descriptor)


def release_all(root, discard_owned_tabs=False, worker_id=None, server=None):
    """Explicit administration/test cleanup; never signal a metadata PID."""
    root = Path(root).resolve()
    parent = root / "tools" / "workers"
    if not parent.exists():
        return
    for directory in parent.iterdir():
        if not directory.is_dir() or directory.is_symlink():
            continue
        if server is not None and directory.name != server:
            continue
        for path in list(directory.glob("*.json")):
            if path.name == "index.json":
                continue
            if worker_id is not None and path.stem != worker_id:
                continue
            metadata = p._read_json(path, 64 * 1024)
            if not _live(metadata, p.process_table()):
                continue
            sock = _socket(metadata, root)
            try:
                _send(sock, {CONTROL: "release", "rootBinding": binding(root), "generation": metadata["generation"],
                    "discardOwnedTabs": discard_owned_tabs})
                if _receive(sock).get(CONTROL) != "released":
                    raise p.ProxyError("The browser worker refused cleanup because it is in use.")
            finally:
                sock.close()
            deadline = time.monotonic() + 5
            while _live(metadata, p.process_table()):
                if time.monotonic() >= deadline:
                    raise p.ProxyError("The browser worker is still closing. No extra signal was sent.")
                time.sleep(0.025)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Relay private persistent browser workers")
    parser.add_argument("--root", required=True)
    parser.add_argument("--account")
    parser.add_argument("--server")
    parser.add_argument("--worker")
    parser.add_argument("--context")
    parser.add_argument("--release-all", action="store_true")
    parser.add_argument("--release-worker")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--discard-owned-tabs", action="store_true")
    options = parser.parse_args(argv)
    try:
        if options.release_all or options.release_worker:
            release_all(options.root, options.discard_owned_tabs, options.release_worker, options.server)
            return 0
        if options.status:
            root, table = Path(options.root).resolve(), p.process_table()
            results = []
            for directory in (root / "tools" / "workers").glob("*"):
                if directory.is_symlink() or not directory.is_dir():
                    continue
                for path in directory.glob("*.json"):
                    if path.name == "index.json":
                        continue
                    metadata = p._read_json(path, 64 * 1024)
                    if isinstance(metadata, dict):
                        results.append({key: metadata.get(key) for key in ("id", "context", "server", "generation", "process", "ready", "used", "upstreamSessionResets")})
                        results[-1]["alive"] = _live(metadata, table)
            print(json.dumps(results, separators=(",", ":")))
            return 0
        configuration = p.load_configuration(options.root, options.account, options.server)
        directory, _ = locations(configuration["root"], options.server)
        deadline = time.monotonic() + CONNECT_TIMEOUT
        metadata = _metadata(directory, options.worker)
        while metadata is None and time.monotonic() < deadline:
            time.sleep(0.025)
            metadata = _metadata(directory, options.worker)
        if (not metadata or metadata.get("context") != options.context or not valid_context(options.context) or
                metadata.get("process") != _runtime_self() or metadata.get("generation") != generation(configuration)):
            return 1
        return Worker(configuration, metadata).serve()
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
