import fcntl
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
import tool_proxy as proxy
import tool_worker


FAKE_UPSTREAM = r'''
import json, os, subprocess, sys, threading, time
guard = threading.Lock()
running = {}
server_requests = {}
def key(value):
    return type(value).__name__, json.dumps(value)
def log(event, **fields):
    data = json.dumps(dict(event=event, pid=os.getpid(), at=time.monotonic(), **fields)) + "\n"
    fd = os.open(os.environ["FAKE_LOG"], os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    os.write(fd, data.encode())
    os.close(fd)
def emit(message):
    with guard:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()
def tool(message, cancelled):
    params, request_id = message.get("params", {}), message["id"]
    name = params.get("name")
    log("start", name=name)
    if name == "crash":
        sys.stderr.write("NEVER_EXPOSE_THIS_SECRET\n")
        sys.stderr.flush()
        os._exit(7)
    if name == "orphan":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        log("descendant", child=child.pid)
        os._exit(7)
    if name == "eof":
        os.close(1)
        time.sleep(20)
        return
    if name == "malformed":
        with guard:
            sys.stdout.write("NEVER_EXPOSE_THIS_SECRET invalid-json\n")
            sys.stdout.flush()
        time.sleep(20)
        return
    if name == "client_request":
        server_requests[key(request_id)] = request_id
        emit({"jsonrpc":"2.0", "id":request_id, "method":"roots/list", "params":{"source":"server"}})
        return
    if name == "notify":
        emit({"jsonrpc":"2.0", "method":"notifications/progress", "params":{"progressToken":"p", "progress":1}})
    delay = params.get("arguments", {}).get("delay", 0.03)
    if name == "ignore_cancel":
        time.sleep(delay)
    else:
        cancelled.wait(delay)
    log("end", name=name)
    if cancelled.is_set():
        emit({"jsonrpc":"2.0", "id":request_id, "error":{"code":-32800, "message":"upstream cancelled"}})
    elif name == "error":
        emit({"jsonrpc":"2.0", "id":request_id, "error":{"code":-32017, "message":"expected structured upstream error"}})
    else:
        emit({"jsonrpc":"2.0", "id":request_id, "result":{"content":[], "echo":params}})
    running.pop(key(request_id), None)
log("launched")
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "notifications/cancelled":
        request_id = message.get("params", {}).get("requestId")
        if key(request_id) in running:
            running[key(request_id)].set()
        log("cancel")
    elif method is None and "id" in message:
        request_id = server_requests.pop(key(message["id"]))
        log("end", name="client_request")
        emit({"jsonrpc":"2.0", "id":request_id, "result":{"reflected":message}})
    elif "id" not in message:
        log("notification", method=method)
        if method == "test/notification":
            emit(message)
    elif method == "tools/call":
        event = threading.Event()
        running[key(message["id"])] = event
        threading.Thread(target=tool, args=(message,event), daemon=True).start()
    elif method == "initialize":
        emit({"jsonrpc":"2.0", "id":message["id"], "result":{"protocolVersion":"2024-11-05", "capabilities":{"tools":{},"resources":{},"tasks":{"list":{},"cancel":{},"requests":{"tools":{"call":{}}}}}, "serverInfo":{"name":"fake","version":"1"}}})
    elif method == "tools/list":
        cursor = message.get("params", {}).get("cursor")
        tools = [{"name":"more", "description":"page two", "inputSchema":{"type":"object"}}] if cursor else [
            {"name":"repl", "description":"original repl description", "inputSchema":{"type":"object"}},
            {"name":"future_tool", "description":"unmodified", "inputSchema":{"type":"object"}}]
        if message.get("params", {}).get("taskTools"):
            tools += [{"name":"optional_task", "inputSchema":{"type":"object"}, "execution":{"taskSupport":"optional"}},
                {"name":"required_task", "inputSchema":{"type":"object"}, "execution":{"taskSupport":"required"}}]
        emit({"jsonrpc":"2.0", "id":message["id"], "result":{"tools":tools, **({"nextCursor":"page2"} if message.get("params", {}).get("paginate") else {})}})
    else:
        emit({"jsonrpc":"2.0", "id":message["id"], "result":{"method":method, "params":message.get("params")}})
'''


def write_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    path.chmod(0o600)


class Connection:
    def __init__(self, fixture, account="a", server="test"):
        self.buffer = bytearray()
        environment = dict(os.environ)
        environment["CLAUDE_CONFIG_DIR"] = fixture.accounts[account]["configDir"]
        environment.pop("CLAUDE_CODE_SESSION_ID", None)
        self.process = subprocess.Popen([sys.executable, "-B", str(Path(proxy.__file__)), "--root", str(fixture.root),
            "--account", account, "--server", server], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=environment, bufsize=0)

    def send(self, message):
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()

    def request(self, method, params=None, request_id=1):
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)

    def call(self, name, arguments=None, request_id=1):
        self.request("tools/call", {"name": name, "arguments": arguments or {}}, request_id)

    def receive(self, timeout=5):
        deadline = time.monotonic() + timeout
        while True:
            position = self.buffer.find(b"\n")
            if position >= 0:
                line = bytes(self.buffer[:position])
                del self.buffer[:position + 1]
                return json.loads(line)
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("Timed out waiting for proxy response")
            ready, _, _ = select.select([self.process.stdout], [], [], left)
            if ready:
                chunk = os.read(self.process.stdout.fileno(), 64 * 1024)
                if not chunk:
                    raise AssertionError("Proxy closed before its response")
                self.buffer.extend(chunk)

    def close(self):
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=4)
        self.process.stdout.close()
        self.process.stderr.close()


class ProxyFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.log = self.root / "upstream.jsonl"
        self.fake = self.root / "fake.py"
        self.fake.write_text(FAKE_UPSTREAM)
        self.accounts = {
            "a": {"id": "a", "isDefault": True, "configDir": str(self.root / "default")},
            "b": {"id": "b", "configDir": str(self.root / "profiles" / "b")},
        }
        for account in self.accounts.values():
            Path(account["configDir"]).mkdir(parents=True)
        self.state = {"version": 1, "accounts": list(self.accounts.values())}
        write_json(self.root / "state.json", self.state)
        self.configure()
        self.addCleanup(self.cleanup_workers)

    def cleanup_workers(self):
        # These are exclusively fake upstreams under this test's temporary root.
        deadline = time.monotonic() + 3
        while True:
            try:
                tool_worker.release_all(self.root, discard_owned_tabs=True)
                return
            except (proxy.ProxyError, OSError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)

    def configure(self, policy="serial"):
        self.registry = {"version": 1, "tools": {"test": {"enabled": True, "coordination": policy,
            "definition": {"command": sys.executable, "args": ["-u", str(self.fake)],
                           "env": {"FAKE_LOG": str(self.log), "SECRET_PROVIDER_KEY": "NEVER_EXPOSE_THIS_SECRET"}}}}}
        write_json(self.root / "shared-tools.json", self.registry)

    def connect(self, account="a"):
        connection = Connection(self, account)
        self.addCleanup(connection.close)
        return connection

    def events(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def wait_event(self, name, count=1, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            events = [event for event in self.events() if event["event"] == name]
            if len(events) >= count:
                return events
            time.sleep(0.01)
        self.fail("Timed out waiting for fake upstream event")

    def lock_is_free(self):
        descriptor = os.open(str(self.root / "tools" / "locks" / "test.lock"), os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(descriptor)

    def test_configuration_validates_account_namespace_and_enabled_definition_before_exec(self):
        configuration = proxy.load_configuration(self.root, "b", "test", {})
        self.assertEqual(configuration["account"]["id"], "b")
        self.assertEqual(configuration["argv"], [sys.executable, "-u", str(self.fake)])
        with self.assertRaises(proxy.ProxyError):
            proxy.load_configuration(self.root, "missing", "test", {})
        with self.assertRaises(proxy.ProxyError):
            proxy.load_configuration(self.root, "b", "test", {"CLAUDE_CONFIG_DIR": self.accounts["a"]["configDir"]})
        self.registry["tools"]["test"]["definition"]["env"]["CLAUDE_CONFIG_DIR"] = self.accounts["a"]["configDir"]
        write_json(self.root / "shared-tools.json", self.registry)
        with self.assertRaises(proxy.ProxyError):
            proxy.load_configuration(self.root, "b", "test", {})
        self.registry["tools"]["test"]["enabled"] = False
        write_json(self.root / "shared-tools.json", self.registry)
        with self.assertRaises(proxy.ProxyError):
            proxy.load_configuration(self.root, "a", "test", {})
        self.assertFalse(self.log.exists())

    def test_other_profile_and_shared_runtime_directory_are_rejected(self):
        self.state["accounts"][1]["configDir"] = self.accounts["a"]["configDir"]
        write_json(self.root / "state.json", self.state)
        with self.assertRaises(proxy.ProxyError):
            proxy.load_configuration(self.root, "b", "test", {})
        self.state["accounts"][1]["configDir"] = str(self.root / "profiles" / "b")
        write_json(self.root / "state.json", self.state)
        (Path(self.accounts["b"]["configDir"]) / "sessions").symlink_to(Path(self.accounts["a"]["configDir"]))
        with self.assertRaises(proxy.ProxyError):
            proxy.load_configuration(self.root, "b", "test", {})

    def test_initialization_notifications_ping_resources_prompts_and_id_types_pass_through(self):
        connection = self.connect()
        connection.request("initialize", {"protocolVersion": "2024-11-05"}, "initialize")
        response = connection.receive()
        self.assertEqual(response["id"], "initialize")
        self.assertEqual(response["result"]["capabilities"], {"tools": {}, "resources": {}})
        notification = {"jsonrpc": "2.0", "method": "test/notification", "params": {"unchanged": [1, "x"]}}
        connection.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        connection.send(notification)
        self.assertEqual(connection.receive(), notification)
        for request_id, method in [(1, "ping"), ("1", "resources/list"), (None, "prompts/list"), (2.5, "prompts/get")]:
            with self.subTest(request_id=request_id):
                params = {"arbitrary": {"x": ["preserved"]}}
                connection.request(method, params, request_id)
                self.assertEqual(connection.receive(), {"jsonrpc": "2.0", "id": request_id,
                    "result": {"method": method, "params": params}})

    def test_two_accounts_serialize_overlapping_calls_for_serial_and_browser_policies(self):
        for policy in ("serial", "browser"):
            with self.subTest(policy=policy):
                self.configure(policy)
                before = len(self.events())
                first, second = self.connect("a"), self.connect("b")
                first.call("hold", {"delay": 0.25}, "first")
                second.call("hold", {"delay": 0.25}, "second")
                self.assertEqual(first.receive()["id"], "first")
                self.assertEqual(second.receive()["id"], "second")
                calls = [event for event in self.events()[before:] if event["event"] in {"start", "end"}]
                self.assertEqual([event["event"] for event in calls], ["start", "end", "start", "end"])
                self.assertNotEqual(calls[0]["pid"], calls[2]["pid"])
                first.close()
                second.close()

    def test_parallel_policy_does_not_serialize_future_tools_or_rewrite_code(self):
        self.configure("parallel")
        first, second = self.connect("a"), self.connect("b")
        code = 'await tab.evaluate(() => ({literal:"unchanged", value: `x${1}`}))'
        first.call("future_tool", {"delay": 0.3, "code": code}, "a")
        second.call("future_tool", {"delay": 0.3}, "b")
        self.assertEqual(first.receive()["result"]["echo"]["arguments"]["code"], code)
        second.receive()
        calls = [event["event"] for event in self.events() if event["event"] in {"start", "end"}]
        self.assertEqual(calls[:2], ["start", "start"])
        first.request("tools/list", request_id="list")
        tools = first.receive()["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["repl", "future_tool"])
        self.assertEqual(tools[0]["description"], "original repl description")

    def test_server_requests_with_same_id_as_active_client_request_are_preserved(self):
        first, second = self.connect("a"), self.connect("b")
        first.call("client_request", request_id="same-id")
        request = first.receive()
        self.assertEqual(request, {"jsonrpc": "2.0", "id": "same-id", "method": "roots/list", "params": {"source": "server"}})
        second.call("hold", request_id=2)
        second.request("ping", request_id="ping")
        self.assertEqual(second.receive()["id"], "ping")
        self.assertEqual(len(self.wait_event("start")), 1)
        reply = {"jsonrpc": "2.0", "id": "same-id", "result": {"roots": []}}
        first.send(reply)
        self.assertEqual(first.receive()["result"]["reflected"], reply)
        self.assertEqual(second.receive()["id"], 2)

    def test_waiting_cancellation_is_immediate_and_never_reaches_upstream(self):
        connection = self.connect()
        self.wait_event("launched")
        descriptor = os.open(str(self.root / "tools" / "locks" / "test.lock"), os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            connection.call("must_not_run", request_id="queued")
            connection.request("ping", request_id="ping")
            self.assertEqual(connection.receive()["id"], "ping")
            connection.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "queued"}})
            response = connection.receive(timeout=1)
            self.assertEqual((response["id"], response["error"]["code"]), ("queued", -32800))
        finally:
            os.close(descriptor)
        connection.request("ping", request_id="after")
        self.assertEqual(connection.receive()["id"], "after")
        self.assertFalse(any(event["event"] == "start" for event in self.events()))

    def test_working_cancellation_passes_through_and_releases_only_after_completion(self):
        first, second = self.connect("a"), self.connect("b")
        first.call("hold", {"delay": 5}, "active")
        self.wait_event("start")
        second.call("hold", request_id="next")
        first.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "active"}})
        response = first.receive()
        self.assertEqual(response["error"], {"code": -32800, "message": "upstream cancelled"})
        self.assertEqual(second.receive()["id"], "next")
        calls = [event["event"] for event in self.events() if event["event"] in {"start", "end"}]
        self.assertEqual(calls, ["start", "end", "start", "end"])

    def test_ignored_cancellation_stops_upstream_before_unlocking(self):
        first, second = self.connect("a"), self.connect("b")
        first.call("ignore_cancel", {"delay": 20}, "active")
        child_pid = self.wait_event("start")[0]["pid"]
        first.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "active"}})
        second.call("hold", request_id="next")
        self.assertEqual(first.receive(timeout=5)["error"]["code"], -32800)
        self.assertEqual(second.receive(timeout=5)["id"], "next")
        first.process.wait(timeout=3)
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)
        self.lock_is_free()

    def test_upstream_structured_error_is_transparent_and_releases_lock(self):
        first, second = self.connect("a"), self.connect("b")
        first.call("error", request_id="failure")
        self.assertEqual(first.receive(), {"jsonrpc": "2.0", "id": "failure",
            "error": {"code": -32017, "message": "expected structured upstream error"}})
        second.call("hold", request_id="after")
        self.assertEqual(second.receive()["id"], "after")

    def test_crash_eof_and_invalid_output_cleanup_and_never_expose_raw_errors(self):
        for name in ("crash", "eof", "malformed"):
            with self.subTest(name=name):
                first = self.connect("a")
                first.call(name, request_id=name)
                response = first.receive()
                self.assertEqual(response["id"], name)
                self.assertEqual(response["error"]["code"], -32000)
                self.assertNotIn("NEVER_EXPOSE", json.dumps(response))
                first.process.wait(timeout=4)
                self.assertNotIn(b"NEVER_EXPOSE", first.process.stderr.read())
                self.lock_is_free()
                second = self.connect("b")
                second.call("hold", request_id="after")
                self.assertEqual(second.receive()["id"], "after")
                first.close()
                second.close()

    def test_client_eof_stops_active_child_and_releases_lock(self):
        connection = self.connect()
        connection.call("hold", {"delay": 20}, "active")
        child_pid = self.wait_event("start")[0]["pid"]
        connection.process.stdin.close()
        connection.process.wait(timeout=4)
        with self.assertRaises(ProcessLookupError):
            os.kill(child_pid, 0)
        self.lock_is_free()

    def test_crashed_leader_cannot_leave_a_running_descendant_holding_its_tool(self):
        connection = self.connect()
        connection.call("orphan", request_id="orphan")
        child_pid = self.wait_event("descendant")[0]["child"]
        self.assertEqual(connection.receive()["error"]["code"], -32000)
        connection.process.wait(timeout=4)
        deadline = time.monotonic() + 2
        while True:
            result = subprocess.run(["/bin/ps", "-p", str(child_pid), "-o", "stat="],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            if not result.stdout.strip() or result.stdout.strip().startswith("Z"):
                break
            if time.monotonic() > deadline:
                self.fail("Upstream descendant remained running after crash cleanup")
            time.sleep(0.01)
        self.lock_is_free()

    def test_browser_tools_are_additive_and_cursor_pages_do_not_duplicate_them(self):
        self.configure("browser")
        connection = self.connect()
        connection.request("tools/list", {"paginate": True}, "list")
        result = connection.receive()["result"]
        self.assertEqual(result["nextCursor"], "page2")
        self.assertEqual([tool["name"] for tool in result["tools"]], ["repl", "future_tool", proxy.CONTEXT_TOOL, proxy.TABS_TOOL])
        self.assertIn("call relay_browser_context", result["tools"][0]["description"])
        self.assertEqual(result["tools"][1]["description"], "unmodified")
        connection.request("tools/list", {"cursor": "page2"}, "next")
        self.assertEqual([tool["name"] for tool in connection.receive()["result"]["tools"]], ["more"])
        connection.call(proxy.CONTEXT_TOOL, request_id="context")
        result = connection.receive()["result"]["structuredContent"]
        self.assertFalse(result["portable"])
        self.assertEqual(result["targetIds"], [])
        self.assertIn("not portable", result["message"])
        self.assertFalse(any(event["event"] == "start" for event in self.events()))

    def test_verified_session_tab_ids_survive_account_handoff_and_upstream_restart(self):
        self.configure("browser")
        session = str(uuid.uuid4())
        runtime = dict(proxy.process_table()[os.getpid()], pid=os.getpid(), sessionId=session)
        for account in self.accounts.values():
            write_json(Path(account["configDir"]) / "sessions" / "runtime.json", runtime)
        first = self.connect("a")
        first.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Target-123"]}, "remember")
        result = first.receive()["result"]["structuredContent"]
        self.assertTrue(result["portable"])
        self.assertEqual(result["targetIds"], ["Target-123"])
        first.close()
        second = self.connect("b")
        second.call(proxy.CONTEXT_TOOL, request_id="restore")
        result = second.receive()["result"]["structuredContent"]
        self.assertEqual(result["targetIds"], ["Target-123"])
        self.assertTrue(result["portable"])
        metadata = json.loads((self.root / "tools" / "browser" / "test.json").read_text())
        self.assertEqual(set(metadata), {"version", "contexts", "claims"})
        self.assertEqual(set(metadata["contexts"]), {"session:" + session})
        self.assertNotIn("NEVER_EXPOSE", json.dumps(metadata))
        self.assertFalse(any(event["event"] == "start" for event in self.events()))

    def test_late_runtime_record_upgrades_existing_claims_and_survives_account_handoff(self):
        self.configure("browser")
        first = self.connect("a")
        first.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Early-Tab"]}, "early")
        result = first.receive()["result"]["structuredContent"]
        self.assertFalse(result["portable"])
        self.assertEqual(result["targetIds"], ["Early-Tab"])
        session = str(uuid.uuid4())
        runtime = dict(proxy.process_table()[os.getpid()], pid=os.getpid(), sessionId=session)
        for account in self.accounts.values():
            write_json(Path(account["configDir"]) / "sessions" / "late.json", runtime)
        first.call(proxy.CONTEXT_TOOL, request_id="upgrade")
        result = first.receive()["result"]["structuredContent"]
        self.assertTrue(result["portable"])
        self.assertEqual(result["targetIds"], ["Early-Tab"])
        first.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Later-Tab"]}, "later")
        self.assertEqual(first.receive()["result"]["structuredContent"]["targetIds"], ["Early-Tab", "Later-Tab"])
        first.close()
        second = self.connect("b")
        second.call(proxy.CONTEXT_TOOL, request_id="restored")
        result = second.receive()["result"]["structuredContent"]
        self.assertTrue(result["portable"])
        self.assertEqual(result["targetIds"], ["Early-Tab", "Later-Tab"])
        metadata = json.loads((self.root / "tools" / "browser" / "test.json").read_text())
        self.assertEqual(set(metadata["contexts"]), {"session:" + session})

    def test_late_invalid_and_ambiguous_records_stay_nonportable_and_verified_binding_never_changes(self):
        self.configure("browser")
        connection = self.connect()
        connection.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Early-Tab"]}, "early")
        self.assertFalse(connection.receive()["result"]["structuredContent"]["portable"])
        directory = Path(self.accounts["a"]["configDir"]) / "sessions"
        runtime = dict(proxy.process_table()[os.getpid()], pid=os.getpid())
        write_json(directory / "late.json", dict(runtime, sessionId="invalid-uuid"))
        connection.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Second-Tab"]}, "invalid")
        result = connection.receive()["result"]["structuredContent"]
        self.assertFalse(result["portable"])
        self.assertEqual(result["targetIds"], ["Early-Tab", "Second-Tab"])
        first_session, second_session = str(uuid.uuid4()), str(uuid.uuid4())
        write_json(directory / "late.json", dict(runtime, sessionId=first_session))
        write_json(directory / "ambiguous.json", dict(runtime, sessionId=second_session))
        connection.call(proxy.CONTEXT_TOOL, request_id="ambiguous")
        self.assertFalse(connection.receive()["result"]["structuredContent"]["portable"])
        (directory / "ambiguous.json").unlink()
        connection.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Third-Tab"]}, "valid")
        self.assertTrue(connection.receive()["result"]["structuredContent"]["portable"])
        write_json(directory / "late.json", dict(runtime, sessionId=second_session))
        connection.call(proxy.CONTEXT_TOOL, request_id="same-binding")
        response = connection.receive()
        self.assertIn("no longer has verified ancestry", response["error"]["message"])
        write_json(directory / "late.json", dict(runtime, sessionId=first_session))
        connection.call(proxy.CONTEXT_TOOL, request_id="restored-binding")
        result = connection.receive()["result"]["structuredContent"]
        self.assertTrue(result["portable"])
        self.assertEqual(result["targetIds"], ["Early-Tab", "Second-Tab", "Third-Tab"])
        metadata = json.loads((self.root / "tools" / "browser" / "test.json").read_text())
        self.assertEqual(set(metadata["contexts"]), {"session:" + first_session})

    def test_transport_bounds_pending_requests_lines_and_queued_bytes(self):
        configuration = proxy.load_configuration(self.root, "a", "test", {})
        transport = proxy.MCPProxy(configuration)
        with patch.object(proxy, "MAX_PENDING", 2):
            for request_id in (1, "1", "excess"):
                transport.client_message({"jsonrpc": "2.0", "id": request_id, "method": "ping"})
        self.assertEqual(len(transport.client_pending), 2)
        frame = json.loads(bytes(transport.to_client.frames[0]))
        self.assertEqual(frame["id"], "excess")
        self.assertIn("pending", frame["error"]["message"])
        incoming, outgoing = os.pipe()
        try:
            os.write(outgoing, b"x" * 20)
            with patch.object(proxy, "MAX_LINE", 10), self.assertRaises(proxy.ProxyError):
                transport._read(incoming, bytearray())
        finally:
            os.close(incoming)
            os.close(outgoing)
        buffer = proxy.WriteBuffer()
        with patch.object(proxy, "MAX_BUFFER", 8), self.assertRaises(proxy.ProxyError):
            buffer.append({"too": "large"})

    def test_serial_and_browser_do_not_advertise_or_dispatch_task_augmented_calls(self):
        for policy in ("serial", "browser"):
            with self.subTest(policy=policy):
                self.configure(policy)
                connection = self.connect()
                connection.request("initialize", request_id="initialize")
                self.assertNotIn("tasks", connection.receive()["result"]["capabilities"])
                connection.request("tools/list", {"taskTools": True}, "list")
                tools = {tool["name"]: tool for tool in connection.receive()["result"]["tools"]}
                self.assertEqual(tools["optional_task"]["execution"]["taskSupport"], "forbidden")
                self.assertNotIn("required_task", tools)
                connection.request("tools/call", {"name": "optional_task", "arguments": {}, "task": {"ttl": 60000}}, "task")
                result = connection.receive()
                self.assertEqual(result["error"], {"code": -32601, "message": proxy.TASK_ERROR})
                connection.call("required_task", request_id="required")
                self.assertEqual(connection.receive()["error"]["message"], proxy.TASK_ERROR)
                connection.request("ping", request_id="after")
                self.assertEqual(connection.receive()["id"], "after")
                connection.close()
        self.assertFalse(any(event["event"] == "start" for event in self.events()))

    def test_parallel_task_capabilities_requests_and_task_methods_remain_transparent(self):
        self.configure("parallel")
        connection = self.connect()
        connection.request("initialize", request_id="initialize")
        self.assertIn("tasks", connection.receive()["result"]["capabilities"])
        connection.request("tools/list", {"taskTools": True}, "list")
        tools = {tool["name"]: tool for tool in connection.receive()["result"]["tools"]}
        self.assertEqual(tools["optional_task"]["execution"]["taskSupport"], "optional")
        self.assertEqual(tools["required_task"]["execution"]["taskSupport"], "required")
        params = {"name": "optional_task", "arguments": {}, "task": {"ttl": 60000}}
        connection.request("tools/call", params, "task")
        self.assertEqual(connection.receive()["result"]["echo"], params)
        for method in ("tasks/list", "tasks/get", "tasks/result", "tasks/cancel"):
            connection.request(method, {"taskId": "task-id"}, method)
            result = connection.receive()
            self.assertEqual(result, {"jsonrpc": "2.0", "id": method,
                "result": {"method": method, "params": {"taskId": "task-id"}}})


class BrowserOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.session_a, self.session_b = str(uuid.uuid4()), str(uuid.uuid4())
        self.table = {
            100: {"ppid": 1, "procStart": "SDK-A"}, 200: {"ppid": 1, "procStart": "SDK-B"},
            101: {"ppid": 100, "procStart": "Proxy-A"}, 201: {"ppid": 200, "procStart": "Proxy-B"},
            301: {"ppid": 100, "procStart": "Proxy-C"},
        }

    def context(self, session, sdk, own):
        evidence = {"sessionId": session, "pid": sdk, "procStart": self.table[sdk]["procStart"]} if session else None
        return proxy.BrowserContext(self.root, "aside", evidence, lambda: dict(self.table), own)

    def test_live_claim_conflicts_are_atomic_release_unregisters_only_self(self):
        first, second = self.context(self.session_a, 100, 101), self.context(self.session_b, 200, 201)
        first.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})
        second.perform(proxy.TABS_TOOL, {"action": "release", "targetIds": ["Tab-A"]})
        self.assertEqual(first.perform(proxy.CONTEXT_TOOL, {})["targetIds"], ["Tab-A"])
        second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-B"]})
        with self.assertRaises(proxy.ProxyError):
            first.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-C", "Tab-B"]})
        self.assertEqual(first.perform(proxy.CONTEXT_TOOL, {})["targetIds"], ["Tab-A"])
        del self.table[100]
        with self.assertRaises(proxy.ProxyError):
            second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})
        del self.table[101]
        self.assertEqual(second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})["targetIds"], ["Tab-A", "Tab-B"])

    def test_portable_claims_survive_dead_source_and_restore_from_same_verified_session(self):
        first = self.context(self.session_a, 100, 101)
        first.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Stable-Tab"]})
        del self.table[101]
        restored = self.context(self.session_a, 100, 301)
        self.assertEqual(restored.perform(proxy.CONTEXT_TOOL, {})["targetIds"], ["Stable-Tab"])
        restored.perform(proxy.TABS_TOOL, {"action": "release", "targetIds": ["Stable-Tab"]})
        self.assertEqual(first.portable, True)

    def test_unverified_connection_claims_are_nonportable_and_dead_claims_are_reclaimable(self):
        first = self.context(None, None, 101)
        result = first.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Temporary-Tab"]})
        self.assertFalse(result["portable"])
        second = self.context(None, None, 201)
        self.assertNotEqual(first.key, second.key)
        self.assertEqual(second.perform(proxy.CONTEXT_TOOL, {})["targetIds"], [])
        with self.assertRaises(proxy.ProxyError):
            second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Temporary-Tab"]})
        del self.table[101]
        result = second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Temporary-Tab"]})
        self.assertEqual(result["targetIds"], ["Temporary-Tab"])

    def test_pid_reuse_does_not_keep_an_old_context_live(self):
        first, second = self.context(self.session_a, 100, 101), self.context(self.session_b, 200, 201)
        first.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})
        self.table[100]["procStart"] = "Different-SDK"
        self.table[101]["procStart"] = "Different-Proxy"
        result = second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})
        self.assertEqual(result["targetIds"], ["Tab-A"])

    def test_failed_process_inspection_does_not_allow_taking_another_live_claim(self):
        first, second = self.context(self.session_a, 100, 101), self.context(self.session_b, 200, 201)
        first.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})
        second.table_reader = lambda: {}
        with self.assertRaises(proxy.ProxyError):
            second.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Tab-A"]})
        self.assertEqual(first.perform(proxy.CONTEXT_TOOL, {})["targetIds"], ["Tab-A"])

    def test_target_ids_are_bounded_not_urls_or_content(self):
        context = self.context(self.session_a, 100, 101)
        for tabs in (["https://example.com"], ["page content here"], ["x"] * (proxy.MAX_TABS + 1)):
            with self.subTest(tabs=tabs[:1]), self.assertRaises(proxy.ProxyError):
                context.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": tabs})

    def test_upgrade_merges_same_session_claims_and_preserves_other_live_ownership(self):
        connection = self.context(None, None, 101)
        same_session = self.context(self.session_a, 100, 301)
        other = self.context(self.session_b, 200, 201)
        connection.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Early-Tab"]})
        same_session.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Existing-Session-Tab"]})
        other.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Other-Tab"]})
        unrelated = {"sessionId": self.session_b, "pid": 200, "procStart": "SDK-B"}
        self.assertFalse(connection.upgrade(unrelated))
        evidence = {"sessionId": self.session_a, "pid": 100, "procStart": "SDK-A"}
        self.assertTrue(connection.upgrade(evidence))
        self.assertEqual(connection.perform(proxy.CONTEXT_TOOL, {})["targetIds"], ["Early-Tab", "Existing-Session-Tab"])
        self.assertEqual(other.perform(proxy.CONTEXT_TOOL, {})["targetIds"], ["Other-Tab"])
        with self.assertRaises(proxy.ProxyError):
            connection.perform(proxy.TABS_TOOL, {"action": "remember", "targetIds": ["Other-Tab"]})
        self.assertFalse(connection.upgrade(unrelated))
        self.assertEqual(connection.key, "session:" + self.session_a)


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.account = {"id": "profile", "configDir": str(self.root)}
        self.table = {10: {"ppid": 1, "procStart": "outer"},
                      20: {"ppid": 10, "procStart": "near"},
                      30: {"ppid": 1, "procStart": "unrelated"}}

    def record(self, name, pid, session=None, started=None):
        session = session or str(uuid.uuid4())
        write_json(self.root / "sessions" / (name + ".json"), {"pid": pid,
            "procStart": started or self.table[pid]["procStart"], "sessionId": session})
        return session

    def test_nearest_verified_ancestor_wins_over_stale_environment_or_outer_session(self):
        outer, near = self.record("outer", 10), self.record("near", 20)
        result = proxy.resolve_provenance(self.account, {"CLAUDE_CODE_SESSION_ID": outer}, self.table, 20)
        self.assertEqual(result, {"sessionId": near, "pid": 20, "procStart": "near"})

    def test_environment_focus_and_unrelated_session_do_not_supply_provenance(self):
        focused = self.record("frontmost", 30)
        write_json(self.root / "state.json", {"workspace": {"cliSessionId": focused}, "selectedSessionId": focused})
        self.assertIsNone(proxy.resolve_provenance(self.account, {"CLAUDE_CODE_SESSION_ID": focused}, self.table, 20))
        self.record("reused-pid", 20, focused, "old-process")
        self.assertIsNone(proxy.resolve_provenance(self.account, {"CLAUDE_CODE_SESSION_ID": focused}, self.table, 20))

    def test_invalid_uuid_and_ambiguous_runtime_are_not_portable(self):
        self.record("invalid", 20, "not-a-uuid")
        self.assertIsNone(proxy.resolve_provenance(self.account, {}, self.table, 20))
        self.record("first", 20)
        self.record("second", 20)
        self.assertIsNone(proxy.resolve_provenance(self.account, {}, self.table, 20))


if __name__ == "__main__":
    unittest.main()
