"""Bounded JSONL MCP transport and local, cross-profile tool coordination.

This file is deliberately standalone: an installed immutable copy needs only
Python's standard library, not Relay's mutable application resources.
"""
from __future__ import annotations

import argparse
from collections import deque
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid


MAX_LINE = 16 * 1024 * 1024
MAX_BUFFER = 64 * 1024 * 1024
MAX_PENDING = 256
MAX_METADATA = 8 * 1024 * 1024
MAX_SESSION_FILES = 4096
MAX_CONTEXTS = 4096
MAX_CLAIMS = 8192
MAX_TABS = 256
CANCEL_GRACE = 2.0
SHUTDOWN_GRACE = 1.0
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
TARGET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z")
CONTEXT_TOOL = "relay_browser_context"
TABS_TOOL = "relay_browser_tabs"
RESERVED_TOOLS = {CONTEXT_TOOL, TABS_TOOL}
TASK_ERROR = "This shared tool requires synchronous calls. Use parallel coordination or a task lifecycle adapter for asynchronous tasks."
BROWSER_GUIDANCE = (
    "\n\nRelay shared browser: call relay_browser_context before browsing. "
    "Create your own tabs with openTab, then use listBrowserTabs only to find "
    "the returned tab's targetId and remember it with relay_browser_tabs. "
    "Do not navigate or claim another conversation's or the user's existing tabs. "
    "After an account handoff, call relay_browser_context again and check or "
    "reattach each owned targetId with attachBrowserTab(targetId). A dedicated "
    "conversation worker keeps its browser connection alive; REPL state may "
    "survive, but verify handles before reusing them. Other conversations have "
    "separate workers and JavaScript state. "
    "A context with portable=false lasts only for this tool connection."
)


class ProxyError(Exception):
    """All public failures are fixed text; never print an upstream exception."""


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ProxyError("Invalid local tool identifier.")
    return value


def _no_constant(_value):
    raise ValueError("Invalid JSON constant")


def _loads(raw):
    return json.loads(raw, parse_constant=_no_constant)


def _read_json(path, limit=MAX_METADATA, missing=None):
    try:
        descriptor = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return missing
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit or info.st_uid != os.getuid():
            raise ProxyError("The local tool metadata could not be verified.")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ProxyError("The local tool metadata is too large.")
        return _loads(raw)
    except (ValueError, UnicodeError, OSError, RecursionError) as error:
        raise ProxyError("The local tool metadata could not be read.") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise ProxyError("The local tool directory could not be verified.")
    os.chmod(path, 0o700)


def _private_file(path):
    descriptor = os.open(str(path), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        os.close(descriptor)
        raise ProxyError("The local tool lock could not be verified.")
    os.fchmod(descriptor, 0o600)
    return descriptor


def _atomic_json(path, value):
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_configuration(root, account_id, server, environ=None):
    """Validate the selected private namespace before starting any executable."""
    root = Path(root).expanduser().resolve()
    account_id, server = _identifier(account_id), _identifier(server)
    state = _read_json(root / "state.json")
    registry = _read_json(root / "shared-tools.json")
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("accounts"), list):
        raise ProxyError("The local account registry is unavailable.")
    matches = [item for item in state["accounts"] if isinstance(item, dict) and item.get("id") == account_id]
    if len(matches) != 1:
        raise ProxyError("The selected tool account is unavailable.")
    account = matches[0]
    raw_directory = account.get("configDir")
    if not isinstance(raw_directory, str) or not Path(raw_directory).is_absolute():
        raise ProxyError("The selected account namespace is invalid.")
    directory = Path(raw_directory).resolve()
    if not directory.is_dir() or (not account.get("isDefault") and
            ((root / "profiles").is_symlink() or Path(raw_directory).is_symlink() or
             directory != (root / "profiles" / account_id).resolve())):
        raise ProxyError("The selected account namespace is invalid.")
    for other in state["accounts"]:
        if (isinstance(other, dict) and other is not account and isinstance(other.get("configDir"), str)
                and Path(other["configDir"]).resolve() == directory):
            raise ProxyError("The selected account namespace is ambiguous.")
    if (directory / "sessions").is_symlink():
        raise ProxyError("The selected account runtime namespace is invalid.")
    if not isinstance(registry, dict) or registry.get("version") != 1 or not isinstance(registry.get("tools"), dict):
        raise ProxyError("The shared tool registry is unavailable.")
    tool = registry["tools"].get(server)
    if not isinstance(tool, dict) or tool.get("enabled") is not True:
        raise ProxyError("The shared tool is unavailable.")
    definition = tool.get("definition")
    policy = tool.get("coordination")
    if not isinstance(definition, dict) or definition.get("type", "stdio") != "stdio" or policy not in {
            "browser", "serial", "parallel"}:
        raise ProxyError("The shared tool configuration is unsupported.")
    command, args, additions = definition.get("command"), definition.get("args", []), definition.get("env", {})
    if (not isinstance(command, str) or not command or "\0" in command or
            not isinstance(args, list) or len(args) > 256 or
            any(not isinstance(value, str) or "\0" in value or len(value) > MAX_LINE for value in args) or
            not isinstance(additions, dict) or len(additions) > 256 or
            any(not isinstance(key, str) or not key or "=" in key or "\0" in key or
                not isinstance(value, str) or "\0" in value for key, value in additions.items())):
        raise ProxyError("The shared tool configuration is invalid.")
    environment = dict(os.environ if environ is None else environ)
    # Check both the launching CLI and the effective child environment. A saved
    # server env must not silently select another Claude account's namespace.
    for candidate in (environment.get("CLAUDE_CONFIG_DIR"), additions.get("CLAUDE_CONFIG_DIR")):
        if candidate is not None and (not candidate or Path(candidate).expanduser().resolve() != directory):
            raise ProxyError("The launching account namespace does not match.")
    environment.update(additions)
    return {"root": root, "account": dict(account, configDir=str(directory)), "server": server,
            "policy": policy, "argv": [command] + args, "environment": environment,
            "upstream_definition": definition}


def process_table():
    """Read no command lines, tokens, or selected-window state."""
    try:
        result = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,lstart="], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, timeout=3,
            env=dict(os.environ, TZ="UTC", LC_ALL="C"))
        if result.returncode:
            raise ProxyError("Local process evidence is unavailable.")
        table = {}
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 7 and parts[0].isdigit() and parts[1].isdigit():
                table[int(parts[0])] = {"ppid": int(parts[1]), "procStart": " ".join(parts[2:])}
        if not table:
            raise ProxyError("Local process evidence is unavailable.")
        return table
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProxyError("Local process evidence is unavailable.") from error


def _runtime(record):
    if not isinstance(record, dict):
        return None
    pid, started = record.get("pid"), record.get("procStart")
    if type(pid) is not int or pid < 2 or not isinstance(started, str) or not started.strip():
        return None
    return {"pid": pid, "procStart": " ".join(started.split())}


def runtime_live(record, table):
    runtime = _runtime(record)
    return bool(runtime and table.get(runtime["pid"], {}).get("procStart") == runtime["procStart"])


def resolve_provenance(account, environ=None, table=None, parent_pid=None):
    """Only a live, start-time-matched ancestor runtime can supply a session ID."""
    try:
        table = process_table() if table is None else table
        ancestor = os.getppid() if parent_pid is None else parent_pid
        distances = {}
        while ancestor > 1 and ancestor not in distances and len(distances) < 128:
            distances[ancestor] = len(distances)
            ancestor = table.get(ancestor, {}).get("ppid", 0)
        directory = Path(account["configDir"]) / "sessions"
        if directory.is_symlink():
            return None
        candidates = []
        for index, path in enumerate(directory.glob("*.json")):
            if index >= MAX_SESSION_FILES:
                return None
            try:
                record = _read_json(path, 64 * 1024, {})
                runtime = _runtime(record)
                if not runtime or runtime["pid"] not in distances or not runtime_live(runtime, table):
                    continue
                session = str(uuid.UUID(record.get("sessionId")))
                candidates.append((distances[runtime["pid"]], session, runtime))
            except (ProxyError, OSError, ValueError, TypeError, AttributeError):
                continue
        if not candidates:
            return None
        nearest = min(item[0] for item in candidates)
        matches = [item for item in candidates if item[0] == nearest]
        if len({item[1] for item in matches}) != 1:
            return None
        # CLAUDE_CODE_SESSION_ID is never evidence by itself. The nearest runtime
        # record is authoritative even if an inherited environment value is stale.
        return dict(matches[0][2], sessionId=matches[0][1])
    except (ProxyError, OSError, ValueError, TypeError, AttributeError):
        return None


class BrowserContext:
    """Persist tab IDs and claims only; never discover or access browser tabs."""

    def __init__(self, root, server, provenance=None, table_reader=process_table, own_pid=None):
        self.root, self.server = Path(root), _identifier(server)
        self.provenance = provenance
        self.portable = bool(provenance)
        self.key = "session:" + provenance["sessionId"] if provenance else "connection:" + str(uuid.uuid4())
        self.table_reader = table_reader
        self.own_pid = os.getpid() if own_pid is None else own_pid
        table = self.table_reader()
        self.lease = _runtime(dict(table.get(self.own_pid, {}), pid=self.own_pid))
        self.directory = self.root / "tools" / "browser"
        self.path = self.directory / (self.server + ".json")

    @contextmanager
    def _state(self):
        _private_directory(self.root / "tools")
        _private_directory(self.directory)
        descriptor = _private_file(self.directory / (self.server + ".lock"))
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ProxyError("The browser context is busy. Try again.") from error
            state = _read_json(self.path, missing={"version": 1, "contexts": {}, "claims": {}})
            self._validate(state)
            yield state
            _atomic_json(self.path, state)
        finally:
            os.close(descriptor)

    @staticmethod
    def _validate(state):
        if (not isinstance(state, dict) or set(state) != {"version", "contexts", "claims"} or state.get("version") != 1 or
                not isinstance(state.get("contexts"), dict) or not isinstance(state.get("claims"), dict) or
                len(state["contexts"]) > MAX_CONTEXTS or len(state["claims"]) > MAX_CLAIMS):
            raise ProxyError("The saved browser context is unavailable.")
        for key, context in state["contexts"].items():
            if (not isinstance(key, str) or not isinstance(context, dict) or set(context) - {"portable", "leases", "runtime"} or
                    type(context.get("portable")) is not bool or not isinstance(context.get("leases"), list) or
                    len(context["leases"]) > 256 or any(not _runtime(item) for item in context["leases"])):
                raise ProxyError("The saved browser context is invalid.")
            try:
                prefix, session = key.split(":", 1)
                uuid.UUID(session)
                if prefix != ("session" if context["portable"] else "connection"):
                    raise ValueError()
            except (ValueError, TypeError, AttributeError) as error:
                raise ProxyError("The saved browser context is invalid.") from error
            if context.get("runtime") is not None and not _runtime(context["runtime"]):
                raise ProxyError("The saved browser context is invalid.")
        if any(not isinstance(tab, str) or not TARGET_ID.fullmatch(tab) or not isinstance(owner, str) or owner not in state["contexts"]
               for tab, owner in state["claims"].items()):
            raise ProxyError("The saved browser claims are invalid.")

    @staticmethod
    def _live(context, table):
        return runtime_live(context.get("runtime"), table) or any(
            runtime_live(lease, table) for lease in context["leases"])

    def _refresh(self, state, table):
        if self.lease is None:
            self.lease = _runtime(dict(table.get(self.own_pid, {}), pid=self.own_pid))
        if not self.lease or not runtime_live(self.lease, table):
            raise ProxyError("The browser connection's local process could not be verified.")
        for key, context in list(state["contexts"].items()):
            context["leases"] = [lease for lease in context["leases"] if runtime_live(lease, table)]
            if not context["portable"] and not context["leases"] and key != self.key:
                state["contexts"].pop(key)
                state["claims"] = {tab: owner for tab, owner in state["claims"].items() if owner != key}
            elif not context["leases"] and not self._live(context, table) and key != self.key and key not in state["claims"].values():
                state["contexts"].pop(key)
        if self.key not in state["contexts"] and len(state["contexts"]) >= MAX_CONTEXTS:
            raise ProxyError("The saved browser context has reached its limit.")
        context = state["contexts"].setdefault(self.key, {"portable": self.portable, "leases": []})
        if self.provenance:
            context["runtime"] = _runtime(self.provenance)
        if self.lease not in context["leases"]:
            if len(context["leases"]) >= 256:
                raise ProxyError("This browser context has too many live connections.")
            context["leases"].append(self.lease)

    def upgrade(self, provenance):
        """Bind once to fresh ancestor evidence, preserving this connection's IDs."""
        if self.portable or not isinstance(provenance, dict):
            return False
        runtime = _runtime(provenance)
        try:
            session = str(uuid.UUID(provenance.get("sessionId")))
        except (ValueError, TypeError, AttributeError):
            return False
        table = self.table_reader()
        ancestor, visited = table.get(self.own_pid, {}).get("ppid", 0), set()
        while ancestor > 1 and ancestor not in visited and len(visited) < 128:
            visited.add(ancestor)
            ancestor = table.get(ancestor, {}).get("ppid", 0)
        if not runtime_live(runtime, table) or runtime["pid"] not in visited:
            return False
        destination = "session:" + session
        with self._state() as state:
            self._refresh(state, table)
            source = state["contexts"][self.key]
            if any(lease != self.lease for lease in source["leases"]):
                raise ProxyError("This browser connection's ownership could not be upgraded safely.")
            context = state["contexts"].get(destination, {"portable": True, "leases": []})
            owned = {tab for tab, owner in state["claims"].items() if owner in {self.key, destination}}
            if len(owned) > MAX_TABS or (self.lease not in context["leases"] and len(context["leases"]) >= 256):
                raise ProxyError("The portable browser context has reached its limit.")
            context["runtime"] = runtime
            if self.lease not in context["leases"]:
                context["leases"].append(self.lease)
            state["contexts"][destination] = context
            for tab, owner in state["claims"].items():
                if owner == self.key:
                    state["claims"][tab] = destination
            state["contexts"].pop(self.key)
        # Change the in-memory identity only after the atomic durable write.
        self.key, self.portable = destination, True
        self.provenance = dict(runtime, sessionId=session)
        return True

    def perform(self, name, arguments):
        if not isinstance(arguments, dict):
            raise ProxyError("Browser context arguments must be an object.")
        action, tabs = None, []
        if name == CONTEXT_TOOL:
            if arguments:
                raise ProxyError("Browser context does not accept arguments.")
        elif name == TABS_TOOL:
            action, tabs = arguments.get("action"), arguments.get("targetIds")
            if (set(arguments) != {"action", "targetIds"} or action not in {"remember", "release"} or
                    not isinstance(tabs, list) or len(tabs) > MAX_TABS or
                    any(not isinstance(tab, str) or not TARGET_ID.fullmatch(tab) for tab in tabs)):
                raise ProxyError("Use remember or release with an array of tab targetIds.")
            tabs = list(dict.fromkeys(tabs))
        else:
            raise ProxyError("Unknown browser context operation.")
        table = self.table_reader()
        with self._state() as state:
            self._refresh(state, table)
            if action == "remember":
                for tab in tabs:
                    owner = state["claims"].get(tab)
                    if owner and owner != self.key and self._live(state["contexts"][owner], table):
                        raise ProxyError("A requested tab belongs to another live conversation. Create your own tab.")
                owned = {tab for tab, owner in state["claims"].items() if owner == self.key}
                if len(owned | set(tabs)) > MAX_TABS or len(set(state["claims"]) | set(tabs)) > MAX_CLAIMS:
                    raise ProxyError("The saved browser tabs have reached their limit.")
                state["claims"].update({tab: self.key for tab in tabs})
            elif action == "release":
                for tab in tabs:
                    if state["claims"].get(tab) == self.key:
                        state["claims"].pop(tab)
            result = {"targetIds": sorted(tab for tab, owner in state["claims"].items() if owner == self.key),
                      "portable": self.portable,
                      "message": ("Reattach these tabs with attachBrowserTab(targetId). REPL variables reset after handoff."
                          if self.portable else "No verified Claude session was found. This context is connection-only and is not portable.")}
        return result


def browser_tools():
    return [
        {"name": CONTEXT_TOOL, "description": "Read this conversation's owned tab IDs before browsing. Reports whether IDs survive an account handoff.",
         "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": TABS_TOOL, "description": "Remember targetIds of tabs you explicitly created, or release only this conversation's claims. Never claim the user's or another conversation's tabs.",
         "inputSchema": {"type": "object", "properties": {"action": {"type": "string", "enum": ["remember", "release"]},
             "targetIds": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_TABS}},
             "required": ["action", "targetIds"], "additionalProperties": False}},
    ]


def _request_key(value):
    # JSON number 1 and string "1" must remain different, as must responses in
    # opposite directions. Do not replace caller IDs with private numeric IDs.
    return type(value).__name__, json.dumps(value, allow_nan=False, separators=(",", ":"))


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class WriteBuffer:
    def __init__(self):
        self.frames, self.size = deque(), 0

    def append(self, message):
        frame = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(frame) > MAX_LINE or self.size + len(frame) > MAX_BUFFER:
            raise ProxyError("The shared tool transport exceeded its buffer limit.")
        self.frames.append(memoryview(frame))
        self.size += len(frame)

    def flush(self, descriptor):
        while self.frames:
            try:
                count = os.write(descriptor, self.frames[0])
            except BlockingIOError:
                return
            if not count:
                raise BrokenPipeError()
            self.size -= count
            if count < len(self.frames[0]):
                self.frames[0] = self.frames[0][count:]
                return
            self.frames.popleft()


class MCPProxy:
    def __init__(self, configuration, input_fd=None, output_fd=None):
        self.configuration = configuration
        self.input_fd = sys.stdin.fileno() if input_fd is None else input_fd
        self.output_fd = sys.stdout.fileno() if output_fd is None else output_fd
        self.child = None
        self.lock_fd, self.active = None, None
        self.client_pending, self.server_pending, self.waiting = {}, set(), deque()
        self.task_required_tools = set()
        self.to_client, self.to_child = WriteBuffer(), WriteBuffer()
        self.client_lines, self.child_lines = bytearray(), bytearray()
        self.stopped, self.shutdown_deadline = False, None
        self.exit_code = 0
        self.context = None
        self.stop_requested = False
        self.child_stopped = False
        if configuration["policy"] == "browser":
            evidence = resolve_provenance(configuration["account"], configuration["environment"])
            try:
                self.context = BrowserContext(configuration["root"], configuration["server"], evidence)
            except ProxyError:
                # Browser MCP remains usable when local process inspection is
                # unavailable. Ownership operations fail closed, with no claims.
                self.context = None

    def _emit(self, value):
        self.to_client.append(value)

    def _forward(self, value):
        self.to_child.append(value)

    def _unlock(self):
        if self.lock_fd is not None:
            fcntl.flock(self.lock_fd, fcntl.LOCK_UN)
        self.active = None

    def _acquire(self):
        if self.configuration["policy"] == "parallel":
            return True
        try:
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def _start_waiting(self):
        while not self.active and self.waiting:
            request = self.waiting[0]
            if not self._acquire():
                return
            self.waiting.popleft()
            self.active = request
            params = request["message"].get("params", {})
            if self.configuration["policy"] == "browser" and isinstance(params, dict) and params.get("name") in RESERVED_TOOLS:
                self._local_browser(request, params)
                continue
            self._forward(request["message"])
            request["sent"] = True
            if self.configuration["policy"] == "parallel":
                self.active = None

    def _local_browser(self, request, params):
        try:
            if self.context is None or not self.context.portable:
                evidence = resolve_provenance(self.configuration["account"], self.configuration["environment"])
                if self.context is None:
                    self.context = BrowserContext(self.configuration["root"], self.configuration["server"], evidence)
                elif evidence:
                    self.context.upgrade(evidence)
            result = self.context.perform(params["name"], params.get("arguments", {}))
            value = {"content": [{"type": "text", "text": json.dumps(result, separators=(",", ":"))}],
                     "structuredContent": result, "isError": False}
        except ProxyError as error:
            value = {"content": [{"type": "text", "text": str(error)}], "isError": True}
        self._emit({"jsonrpc": "2.0", "id": request["message"]["id"], "result": value})
        self.client_pending.pop(request["key"], None)
        self._unlock()

    def _cancel(self, message):
        params = message.get("params")
        if not isinstance(params, dict) or "requestId" not in params:
            self._forward(message)
            return
        key = _request_key(params["requestId"])
        request = self.client_pending.get(key)
        if request and request["message"].get("method") == "tools/call":
            if not request["sent"]:
                self.waiting.remove(request)
                self.client_pending.pop(key, None)
                self._emit(_error(request["message"]["id"], -32800, "The shared tool request was cancelled."))
                return
            request.setdefault("cancel_deadline", time.monotonic() + CANCEL_GRACE)
        self._forward(message)

    def client_message(self, message):
        if not isinstance(message, dict):
            self._emit(_error(None, -32600, "Expected one JSON-RPC object per line."))
            return
        method = message.get("method")
        if method == "notifications/cancelled" and "id" not in message:
            self._cancel(message)
            return
        if method is not None and "id" in message:
            key = _request_key(message["id"])
            if key in self.client_pending:
                self._emit(_error(message["id"], -32600, "This request ID is already pending."))
                return
            if len(self.client_pending) >= MAX_PENDING:
                self._emit(_error(message["id"], -32000, "The shared tool has too many pending requests."))
                return
            params = message.get("params", {})
            if (method == "tools/call" and self.configuration["policy"] != "parallel" and
                    isinstance(params, dict) and ("task" in params or params.get("name") in self.task_required_tools)):
                self._emit(_error(message["id"], -32601, TASK_ERROR))
                return
            request = {"message": message, "key": key, "sent": False}
            self.client_pending[key] = request
            if method == "tools/call":
                self.waiting.append(request)
            else:
                self._forward(message)
                request["sent"] = True
        else:
            if method is None and "id" in message:
                self.server_pending.discard(_request_key(message["id"]))
            self._forward(message)

    def upstream_message(self, message):
        if not isinstance(message, dict):
            raise ProxyError("The shared tool sent an invalid protocol message.")
        method = message.get("method")
        if method is not None and "id" in message:
            key = _request_key(message["id"])
            if len(self.server_pending) >= MAX_PENDING:
                raise ProxyError("The shared tool has too many pending requests.")
            self.server_pending.add(key)
        elif method is None and "id" in message:
            key = _request_key(message["id"])
            request = self.client_pending.get(key)
            if request:
                if not request["sent"]:
                    raise ProxyError("The shared tool responded to a request that was not sent.")
                request_method = request["message"].get("method")
                if self.configuration["policy"] != "parallel":
                    if request_method == "initialize":
                        message = self._synchronous_capabilities(message)
                    elif request_method == "tools/list":
                        message = self._coordinated_list(message, request["message"])
                self.client_pending.pop(key)
                if self.active is request:
                    self._unlock()
        self._emit(message)

    @staticmethod
    def _synchronous_capabilities(message):
        result = message.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("capabilities"), dict):
            return message
        capabilities = dict(result["capabilities"])
        capabilities.pop("tasks", None)
        return dict(message, result=dict(result, capabilities=capabilities))

    def _coordinated_list(self, message, request):
        result = message.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            return message
        params = request.get("params", {})
        if not isinstance(params, dict) or not params.get("cursor"):
            self.task_required_tools.clear()
        tools = []
        for tool in result["tools"]:
            if not isinstance(tool, dict):
                tools.append(tool)
                continue
            if self.configuration["policy"] == "browser" and tool.get("name") in RESERVED_TOOLS:
                raise ProxyError("The browser tool uses a reserved coordination name.")
            tool = dict(tool)
            name = tool.get("name", "")
            execution = tool.get("execution")
            if isinstance(execution, dict) and execution.get("taskSupport") == "required":
                if isinstance(name, str):
                    if len(self.task_required_tools) >= MAX_CLAIMS and name not in self.task_required_tools:
                        raise ProxyError("The shared tool list exceeded its coordination limit.")
                    self.task_required_tools.add(name)
                continue
            if isinstance(execution, dict) and "taskSupport" in execution:
                tool["execution"] = dict(execution, taskSupport="forbidden")
            if self.configuration["policy"] == "browser" and isinstance(name, str) and (name == "repl" or name.endswith("__repl")):
                description = tool.get("description", "")
                tool["description"] = (description if isinstance(description, str) else "") + BROWSER_GUIDANCE
            tools.append(tool)
        if self.configuration["policy"] == "browser" and (not isinstance(params, dict) or not params.get("cursor")):
            tools.extend(browser_tools())
        return dict(message, result=dict(result, tools=tools))

    def _read(self, descriptor, buffer, upstream=False):
        raw = os.read(descriptor, 64 * 1024)
        if not raw:
            if buffer.strip():
                raise ProxyError("The shared tool transport ended during a message.")
            self.shutdown(respond=upstream)
            return
        buffer.extend(raw)
        while True:
            end = buffer.find(b"\n")
            if end < 0:
                if len(buffer) > MAX_LINE:
                    raise ProxyError("The shared tool message exceeded its size limit.")
                break
            if end + 1 > MAX_LINE:
                raise ProxyError("The shared tool message exceeded its size limit.")
            line = bytes(buffer[:end])
            del buffer[:end + 1]
            if not line.strip():
                continue
            try:
                message = _loads(line)
            except (ValueError, UnicodeError, RecursionError):
                if upstream:
                    raise ProxyError("The shared tool sent invalid JSON.")
                self._emit(_error(None, -32700, "The request was not valid JSON."))
                continue
            if upstream:
                self.upstream_message(message)
            else:
                self.client_message(message)

    def _stop_child(self):
        if self.child is None or self.child_stopped:
            return
        # The upstream owns a new process group. Terminate it even after the
        # leader exits, so its descendants cannot keep a serialized call alive.
        self.child.poll()
        self._signal_child_group(signal.SIGTERM)
        try:
            self.child.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass
        self._signal_child_group(signal.SIGKILL)
        try:
            self.child.wait(timeout=0.75)
        except subprocess.TimeoutExpired:
            # Never release a held coordination lock with a live leader.
            raise ProxyError("The shared tool process could not be stopped.")
        self.child_stopped = True

    def _signal_child_group(self, signum):
        try:
            os.killpg(self.child.pid, signum)
        except ProcessLookupError:
            pass
        except PermissionError as error:
            # Darwin can return EPERM for a group containing only its exited,
            # unreaped leader. Do not confuse that with a live group which the
            # proxy was unable to stop.
            if self.child.poll() is None or self._child_group_live():
                raise ProxyError("The shared tool process could not be stopped.") from error

    def _child_group_live(self):
        result = subprocess.run(["/bin/ps", "-axo", "pid=,pgid=,stat="], stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, timeout=3)
        if result.returncode:
            raise ProxyError("Local tool process cleanup could not be verified.")
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[1] == str(self.child.pid) and not parts[2].startswith("Z"):
                return True
        return False

    def shutdown(self, respond=True):
        if self.stopped:
            return
        self.stopped = True
        self.shutdown_deadline = time.monotonic() + SHUTDOWN_GRACE
        self._stop_child()
        self._unlock()
        if respond:
            for request in self.client_pending.values():
                cancelled = "cancel_deadline" in request
                self._emit(_error(request["message"]["id"], -32800 if cancelled else -32000,
                    "The shared tool request was cancelled." if cancelled else
                    "The shared tool connection ended. Reconnect the tool and try again."))
            if self.client_pending:
                self.exit_code = 1
        self.client_pending.clear()
        self.waiting.clear()
        self.to_child = WriteBuffer()

    def run(self):
        if self.configuration["policy"] == "browser":
            from tool_worker import run_frontend
            return run_frontend(self.configuration, self.input_fd, self.output_fd)
        previous_signals, flags = {}, {}
        try:
            if self.configuration["policy"] != "parallel":
                _private_directory(self.configuration["root"] / "tools")
                _private_directory(self.configuration["root"] / "tools" / "locks")
                self.lock_fd = _private_file(self.configuration["root"] / "tools" / "locks" /
                                             (self.configuration["server"] + ".lock"))
            self.child = subprocess.Popen(self.configuration["argv"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.configuration["environment"],
                bufsize=0, start_new_session=True)
            descriptors = [self.input_fd, self.output_fd, self.child.stdin.fileno(), self.child.stdout.fileno()]
            for descriptor in descriptors:
                flags[descriptor] = fcntl.fcntl(descriptor, fcntl.F_GETFL)
                os.set_blocking(descriptor, False)
            for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                previous_signals[signum] = signal.getsignal(signum)
                signal.signal(signum, lambda _signal, _frame: setattr(self, "stop_requested", True))
            while True:
                if self.stop_requested and not self.stopped:
                    self.shutdown(respond=False)
                if not self.stopped:
                    expired = any(request.get("cancel_deadline", float("inf")) <= time.monotonic()
                                  for request in self.client_pending.values())
                    if expired:
                        self.shutdown()
                    else:
                        self._start_waiting()
                if self.stopped and (not self.to_client.frames or time.monotonic() >= self.shutdown_deadline):
                    break
                readers = [] if self.stopped else [self.input_fd, self.child.stdout.fileno()]
                writers = [self.output_fd] if self.to_client.frames else []
                if not self.stopped and self.to_child.frames:
                    writers.append(self.child.stdin.fileno())
                readable, writable, _ = select.select(readers, writers, [], 0.025)
                for descriptor in readable:
                    if self.stopped:
                        break
                    self._read(descriptor, self.client_lines if descriptor == self.input_fd else self.child_lines,
                               upstream=descriptor != self.input_fd)
                for descriptor in writable:
                    if descriptor == self.output_fd:
                        self.to_client.flush(descriptor)
                    elif not self.stopped:
                        self.to_child.flush(descriptor)
                if not self.stopped and self.child.poll() is not None:
                    # Drain a final complete response before reporting EOF.
                    while not self.stopped:
                        ready, _, _ = select.select([self.child.stdout.fileno()], [], [], 0)
                        if not ready:
                            self.shutdown()
                            break
                        self._read(self.child.stdout.fileno(), self.child_lines, upstream=True)
            return self.exit_code
        except Exception:
            self.exit_code = 1
            try:
                self.shutdown()
                self.to_client.flush(self.output_fd)
            except Exception:
                pass
            return 1
        finally:
            # No raw stderr, command definitions, environment, or traceback ever
            # reaches the client or a log, including errors from process cleanup.
            try:
                self._stop_child()
            except Exception:
                pass
            if self.lock_fd is not None:
                os.close(self.lock_fd)
            for descriptor, original in flags.items():
                try:
                    fcntl.fcntl(descriptor, fcntl.F_SETFL, original)
                except OSError:
                    pass
            for signum, handler in previous_signals.items():
                signal.signal(signum, handler)
            if self.child:
                self.child.stdin.close()
                self.child.stdout.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Relay shared stdio MCP proxy")
    parser.add_argument("--root", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--server", required=True)
    options = parser.parse_args(argv)
    try:
        configuration = load_configuration(options.root, options.account, options.server)
        return MCPProxy(configuration).run()
    except Exception:
        sys.stderr.write("Relay could not start the shared tool connection. Check its local configuration.\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
