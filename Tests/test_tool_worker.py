"""Real subprocesses and private sockets, exclusively with a fake MCP backend."""
import copy
import json
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
import tool_proxy as proxy
import tool_worker
import test_tool_proxy as fixtures
from test_tool_proxy import Connection, FAKE_UPSTREAM, write_json


STATEFUL_UPSTREAM = FAKE_UPSTREAM.replace("running = {}", "running = {}\nstate = {}")
STATEFUL_UPSTREAM = STATEFUL_UPSTREAM.replace('    log("start", name=name)\n', '''    log("start", name=name)
    if name in {"set_state", "get_state"}:
        if name == "set_state":
            state.update(params.get("arguments", {}))
        log("end", name=name)
        emit({"jsonrpc":"2.0", "id":request_id, "result":{"content":[], "state":dict(state), "pid":os.getpid()}})
        return
''')
STATEFUL_UPSTREAM = STATEFUL_UPSTREAM.replace('    elif method == "initialize":\n', '    elif method == "initialize":\n        log("initialize")\n')

SDK_WRAPPER = r'''
import json, os, pathlib, subprocess, sys
sys.path.insert(0, sys.argv[1])
import tool_proxy as p
root, account, session, helper, config = sys.argv[2:]
directory = pathlib.Path(config) / "sessions"
directory.mkdir(parents=True, exist_ok=True)
runtime = dict(p.process_table()[os.getpid()], pid=os.getpid(), sessionId=session)
p._atomic_json(directory / ("sdk-" + str(os.getpid()) + ".json"), runtime)
child = subprocess.Popen([sys.executable, "-B", helper, "--root", root, "--account", account, "--server", "test"])
sys.exit(child.wait())
'''


class SDKConnection(Connection):
    def __init__(self, fixture, account, session, helper=None):
        self.buffer = bytearray()
        environment = dict(os.environ, CLAUDE_CONFIG_DIR=fixture.accounts[account]["configDir"])
        environment.pop("CLAUDE_CODE_SESSION_ID", None)
        self.process = subprocess.Popen([sys.executable, "-B", str(fixture.sdk_wrapper), str(Path(proxy.__file__).parent),
            str(fixture.root), account, session, str(helper or proxy.__file__), fixture.accounts[account]["configDir"]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment, bufsize=0)


class WorkerTests(unittest.TestCase):
    configure = fixtures.ProxyFixture.configure
    events = fixtures.ProxyFixture.events
    wait_event = fixtures.ProxyFixture.wait_event
    cleanup_workers = fixtures.ProxyFixture.cleanup_workers

    def setUp(self):
        fixtures.ProxyFixture.setUp(self)
        self.configure("browser")
        self.fake.write_text(STATEFUL_UPSTREAM)
        self.sdk_wrapper = self.root / "fake_sdk.py"
        self.sdk_wrapper.write_text(SDK_WRAPPER)

    def sdk(self, account="a", session=None, helper=None):
        connection = SDKConnection(self, account, session or str(uuid.uuid4()), helper)
        self.addCleanup(connection.close)
        return connection

    def anonymous(self, account="a"):
        connection = Connection(self, account)
        self.addCleanup(connection.close)
        return connection

    def initialize(self, connection, request_id=1, capabilities=None):
        connection.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": capabilities or {},
            "clientInfo": {"name": "test", "version": "1"}}, request_id)
        result = connection.receive()
        connection.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return result

    def context(self, connection, request_id="context"):
        connection.call(proxy.CONTEXT_TOOL, request_id=request_id)
        return connection.receive()["result"]["structuredContent"]

    def metadata(self):
        directory = self.root / "tools" / "workers" / "test"
        return [json.loads(path.read_text()) for path in directory.glob("*.json") if path.name != "index.json"]

    def remember(self, connection, tabs):
        connection.call(proxy.TABS_TOOL, {"action": "remember", "targetIds": tabs}, "remember")
        return connection.receive()["result"]

    def aside_backend(self):
        script = STATEFUL_UPSTREAM.replace('    log("start", name=name)\n', '''    log("start", name=name)
    if name == "repl":
        case = params.get("arguments", {}).get("case")
        result = {"content":[{"type":"text","text":"REPL session not found"}], "isError":True}
        if case == "missing":
            state.clear()
        elif case == "success_text":
            result["isError"] = False
        elif case == "code_error":
            result["content"][0]["text"] = "Error: REPL session not found"
        elif case == "extra_content":
            result["content"].append({"type":"text","text":"ordinary tool output"})
        log("end", name=name)
        emit({"jsonrpc":"2.0", "id":request_id, "result":result})
        return
''')
        executable = self.root / "aside"
        executable.write_text("#!" + sys.executable + "\n" + script)
        executable.chmod(0o700)
        self.registry["tools"]["test"]["definition"].update(command=str(executable), args=[])
        write_json(self.root / "shared-tools.json", self.registry)

    def test_missing_aside_repl_reports_lost_state_without_replaying_actions_or_releasing_tabs(self):
        self.aside_backend()
        connection = self.sdk()
        self.initialize(connection)
        connection.call("set_state", {"counter":17}, "write")
        original = connection.receive()["result"]
        self.remember(connection, ["Prior-Tab"])
        before = self.context(connection)
        connection.call("repl", {"case":"missing"}, "lost")
        failure = connection.receive()["result"]
        self.assertTrue(failure["isError"])
        after = self.context(connection, "after")
        self.assertEqual(after.get("upstreamSessionResets"), 1)
        self.assertEqual(after["workerId"], before["workerId"])
        self.assertEqual(after["targetIds"], ["Prior-Tab"])
        self.assertTrue(after["portable"])
        connection.call("get_state", request_id="fresh")
        fresh = connection.receive()["result"]
        self.assertEqual(fresh["state"], {})
        self.assertEqual(fresh["pid"], original["pid"])
        self.assertEqual(len([e for e in self.events() if e.get("event") == "start" and e.get("name") == "repl"]), 1)

    def test_page_output_and_repl_code_errors_do_not_report_a_provider_session_reset(self):
        self.aside_backend()
        connection = self.sdk()
        self.initialize(connection)
        connection.call("set_state", {"counter":17}, "write")
        original = connection.receive()["result"]
        for case in ["success_text", "code_error", "extra_content"]:
            with self.subTest(case=case):
                connection.call("repl", {"case":case}, case)
                connection.receive()
                self.assertEqual(self.context(connection, "context-"+case).get("upstreamSessionResets", 0), 0)
        connection.call("get_state", request_id="same")
        self.assertEqual(connection.receive()["result"], original)

    def test_another_browser_provider_cannot_trigger_aside_session_reset_handling(self):
        self.aside_backend()
        self.registry["tools"]["test"]["definition"].update(command=sys.executable, args=[str(self.root/"aside")])
        write_json(self.root / "shared-tools.json", self.registry)
        connection = self.sdk()
        self.initialize(connection)
        connection.call("repl", {"case":"missing"}, "other-provider")
        self.assertTrue(connection.receive()["result"]["isError"])
        self.assertEqual(self.context(connection).get("upstreamSessionResets", 0), 0)

    def test_sdk_exit_and_cross_account_reconnect_preserve_same_child_repl_and_tabs(self):
        session = str(uuid.uuid4())
        source = self.sdk("a", session)
        self.initialize(source)
        source.call("set_state", {"page": "Example Domain fake page contents", "counter": 17}, "write")
        original = source.receive()["result"]
        self.assertFalse(self.remember(source, ["Example-Tab"])["isError"])
        info = self.context(source)
        worker = self.metadata()[0]
        self.assertTrue(info["portable"])
        source_pid = source.process.pid
        source.close()
        self.assertNotIn(source_pid, proxy.process_table())
        self.assertTrue(proxy.runtime_live(worker["process"], proxy.process_table()))
        target = self.sdk("b", session)
        self.assertEqual(self.initialize(target, "new-init")["id"], "new-init")
        target.call("get_state", request_id="read")
        restored = target.receive()["result"]
        self.assertEqual(restored, original)
        self.assertEqual(self.context(target)["targetIds"], ["Example-Tab"])
        self.assertEqual(self.context(target)["workerId"], info["workerId"])
        self.assertEqual(len([event for event in self.events() if event["event"] == "initialize"]), 1)
        raw = "".join(path.read_text() for path in (self.root / "tools" / "workers").rglob("*.json"))
        self.assertNotIn("Example Domain fake page contents", raw)
        self.assertNotIn("SECRET_PROVIDER_KEY", raw)

    def test_different_conversations_have_separate_children_globals_and_live_claims(self):
        first = self.sdk("a", str(uuid.uuid4()))
        self.initialize(first)
        first.call("set_state", {"privateGlobal": "conversation A"}, "set")
        first_pid = first.receive()["result"]["pid"]
        self.remember(first, ["Only-A"])
        first.close()
        second = self.sdk("b", str(uuid.uuid4()))
        self.initialize(second)
        second.call("get_state", request_id="get")
        other = second.receive()["result"]
        self.assertEqual(other["state"], {})
        self.assertNotEqual(other["pid"], first_pid)
        conflict = self.remember(second, ["Only-A"])
        self.assertTrue(conflict["isError"])
        self.assertIn("another live conversation", conflict["content"][0]["text"])
        self.assertEqual(len(self.metadata()), 2)

    def test_late_provenance_promotes_same_worker_and_preserves_existing_js_state(self):
        connection = self.anonymous()
        self.initialize(connection)
        connection.call("set_state", {"early": "unchanged"}, "early")
        original = connection.receive()["result"]
        self.remember(connection, ["Early-Tab"])
        before = self.context(connection)
        self.assertFalse(before["portable"])
        session = str(uuid.uuid4())
        runtime = dict(proxy.process_table()[os.getpid()], pid=os.getpid(), sessionId=session)
        for account in self.accounts.values():
            write_json(Path(account["configDir"]) / "sessions" / "later.json", runtime)
        after = self.context(connection)
        self.assertTrue(after["portable"])
        self.assertEqual(after["workerId"], before["workerId"])
        connection.call("get_state", request_id="same")
        self.assertEqual(connection.receive()["result"], original)
        self.assertEqual(after["targetIds"], ["Early-Tab"])
        connection.close()
        second = self.anonymous("b")
        self.initialize(second)
        second.call("get_state", request_id="restored")
        self.assertEqual(second.receive()["result"], original)

    def test_empty_prewarmed_connection_adopts_existing_worker_after_runtime_appears(self):
        session = str(uuid.uuid4())
        source = self.sdk("a", session)
        self.initialize(source)
        source.call("set_state", {"value": "source's retained state"}, "set")
        original = source.receive()["result"]
        self.remember(source, ["Stable-Tab"])
        source.close()
        destination = self.anonymous("b")
        self.initialize(destination)
        self.assertFalse(self.context(destination)["portable"])
        runtime = dict(proxy.process_table()[os.getpid()], pid=os.getpid(), sessionId=session)
        write_json(Path(self.accounts["b"]["configDir"]) / "sessions" / "new-binding.json", runtime)
        result = self.context(destination)
        self.assertTrue(result["portable"])
        self.assertEqual(result["targetIds"], ["Stable-Tab"])
        destination.call("get_state", request_id="get")
        self.assertEqual(destination.receive()["result"], original)

    def test_stateful_unverified_worker_cannot_replace_an_existing_verified_worker(self):
        session = str(uuid.uuid4())
        verified = self.sdk("a", session)
        self.initialize(verified)
        verified.call("set_state", {"value": "verified"}, "set")
        verified.receive()
        anonymous = self.anonymous("b")
        self.initialize(anonymous)
        anonymous.call("set_state", {"value": "provisional"}, "set")
        provisional = anonymous.receive()["result"]
        runtime = dict(proxy.process_table()[os.getpid()], pid=os.getpid(), sessionId=session)
        path = Path(self.accounts["b"]["configDir"]) / "sessions" / "late.json"
        write_json(path, runtime)
        anonymous.call(proxy.CONTEXT_TOOL, request_id="conflict")
        error = anonymous.receive()["error"]
        self.assertIn("already has state", error["message"])
        path.unlink()
        anonymous.call("get_state", request_id="preserved")
        self.assertEqual(anonymous.receive()["result"], provisional)

    def test_two_frontends_same_session_preserve_ids_server_requests_and_init_negotiation(self):
        session = str(uuid.uuid4())
        first, second = self.sdk("a", session), self.sdk("b", session)
        self.initialize(first, "1")
        self.initialize(second, 1)
        first.call("client_request", request_id=None)
        request = first.receive()
        self.assertEqual((request["id"], request["method"]), (None, "roots/list"))
        second.request("ping", {"unchanged": [1, "1"]}, None)
        self.assertEqual(second.receive()["id"], None)
        response = {"jsonrpc": "2.0", "id": None, "result": {"roots": []}}
        first.send(response)
        self.assertEqual(first.receive()["result"]["reflected"]["result"], {"roots": []})
        # The private upstream request ID is intentionally scoped internally;
        # both external JSON ID values and their types remain unchanged.
        for connection, request_id in ((first, "1"), (second, 1)):
            connection.request("resources/list", {"x": 2}, request_id)
            self.assertEqual(connection.receive(), {"jsonrpc": "2.0", "id": request_id,
                "result": {"method": "resources/list", "params": {"x": 2}}})
        third = self.sdk("b", session)
        result = self.initialize(third, "incompatible", {"roots": {"listChanged": True}})
        self.assertEqual(result["error"]["code"], -32602)

    def test_verified_frontend_cannot_access_worker_after_runtime_disappears_or_rebinds(self):
        session = str(uuid.uuid4())
        connection = self.sdk("a", session)
        self.initialize(connection)
        connection.call("set_state", {"value": "verified original"}, "set")
        original = connection.receive()["result"]
        worker_id = self.context(connection)["workerId"]
        path = Path(self.accounts["a"]["configDir"]) / "sessions" / ("sdk-" + str(connection.process.pid) + ".json")
        runtime = json.loads(path.read_text())
        path.unlink()
        connection.call("get_state", request_id="missing")
        self.assertIn("no longer has verified ancestry", connection.receive()["error"]["message"])
        write_json(path, dict(runtime, sessionId=str(uuid.uuid4())))
        connection.call("get_state", request_id="rebound")
        self.assertIn("no longer has verified ancestry", connection.receive()["error"]["message"])
        self.assertEqual(self.metadata()[0]["context"], "session:" + session)
        write_json(path, runtime)
        connection.call("get_state", request_id="restored")
        self.assertEqual(connection.receive()["result"], original)
        self.assertEqual(self.context(connection)["workerId"], worker_id)

    def test_queued_call_rechecks_verified_identity_after_waiting_for_global_lock(self):
        first, second = self.sdk("a"), self.sdk("b")
        self.initialize(first)
        self.initialize(second)
        first.call("hold", {"delay": 10}, "active")
        self.wait_event("start")
        second.call("get_state", request_id="queued")
        second.request("ping", request_id="accepted")
        self.assertEqual(second.receive()["id"], "accepted")
        path = Path(self.accounts["b"]["configDir"]) / "sessions" / ("sdk-" + str(second.process.pid) + ".json")
        runtime = json.loads(path.read_text())
        write_json(path, dict(runtime, sessionId=str(uuid.uuid4())))
        first.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "active"}})
        self.assertEqual(first.receive()["error"]["code"], -32800)
        self.assertIn("no longer has verified ancestry", second.receive()["error"]["message"])
        self.assertFalse(any(item.get("name") == "get_state" for item in self.events()))
        write_json(path, runtime)

    def test_definition_change_fails_closed_and_keeps_old_worker_and_state(self):
        session = str(uuid.uuid4())
        first = self.sdk("a", session)
        self.initialize(first)
        first.call("set_state", {"keep": "original"}, "set")
        original = first.receive()["result"]
        worker = self.metadata()[0]
        first.close()
        saved = copy.deepcopy(self.registry)
        self.registry["tools"]["test"]["definition"]["env"]["NEW_PROVIDER_SETTING"] = "changed"
        write_json(self.root / "shared-tools.json", self.registry)
        second = self.sdk("b", session)
        second.process.wait(timeout=6)
        self.assertIn(b"configuration changed", second.process.stderr.read())
        self.assertTrue(proxy.runtime_live(worker["process"], proxy.process_table()))
        self.assertEqual(len([item for item in self.events() if item["event"] == "launched"]), 1)
        write_json(self.root / "shared-tools.json", saved)
        restored = self.sdk("b", session)
        self.initialize(restored)
        restored.call("get_state", request_id="get")
        self.assertEqual(restored.receive()["result"], original)

    def test_configuration_change_does_not_block_cancellation_of_existing_work(self):
        connection = self.sdk()
        self.initialize(connection)
        connection.call("set_state", {"value": "retained after cancel"}, "set")
        original = connection.receive()["result"]
        connection.call("hold", {"delay": 10}, "active")
        self.wait_event("start", count=2)
        saved = copy.deepcopy(self.registry)
        self.registry["tools"]["test"]["definition"]["env"]["CHANGED"] = "true"
        write_json(self.root / "shared-tools.json", self.registry)
        connection.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "active"}})
        self.assertEqual(connection.receive(timeout=2)["error"]["code"], -32800)
        write_json(self.root / "shared-tools.json", saved)
        connection.call("get_state", request_id="get")
        self.assertEqual(connection.receive()["result"], original)

    def test_recoverable_missing_alias_reuses_worker_without_spawning_second_repl(self):
        session = str(uuid.uuid4())
        connection = self.sdk("a", session)
        self.initialize(connection)
        connection.call("set_state", {"value": "same backend"}, "set")
        original = connection.receive()["result"]
        connection.close()
        path = self.root / "tools" / "workers" / "test" / "index.json"
        value = json.loads(path.read_text())
        value["contexts"].pop("session:" + session)
        write_json(path, value)
        second = self.sdk("b", session)
        self.initialize(second)
        second.call("get_state", request_id="get")
        self.assertEqual(second.receive()["result"], original)
        self.assertEqual(len([item for item in self.events() if item["event"] == "launched"]), 1)

    def test_compatible_new_helper_directory_reuses_existing_worker(self):
        session = str(uuid.uuid4())
        first = self.sdk("a", session)
        self.initialize(first)
        first.call("set_state", {"keep": "helper update"}, "set")
        original = first.receive()["result"]
        worker_id = self.context(first)["workerId"]
        first.close()
        helper = self.root / "different-immutable-helper"
        helper.mkdir()
        for name in ("tool_proxy.py", "tool_worker.py"):
            shutil.copyfile(Path(proxy.__file__).parent / name, helper / name)
        second = self.sdk("b", session, helper / "tool_proxy.py")
        self.initialize(second)
        second.call("get_state", request_id="get")
        self.assertEqual(second.receive()["result"], original)
        self.assertEqual(self.context(second)["workerId"], worker_id)

    def test_child_crash_is_reported_and_reconnect_marks_lost_backend_state(self):
        session = str(uuid.uuid4())
        first = self.sdk("a", session)
        self.initialize(first)
        first.call("crash", request_id="crash")
        self.assertEqual(first.receive()["error"]["code"], -32000)
        first.process.wait(timeout=4)
        second = self.sdk("b", session)
        self.initialize(second)
        result = self.context(second)
        self.assertTrue(result["recoveredAfterExit"])
        self.assertIn("may be gone", result["message"])

    def test_cancel_queued_and_active_browser_calls_keep_lock_until_completion(self):
        first, second = self.sdk("a"), self.sdk("b")
        self.initialize(first)
        self.initialize(second)
        first.call("hold", {"delay": 10}, "active")
        self.wait_event("start")
        second.call("must_not_run", request_id="queued")
        second.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "queued"}})
        result = second.receive()
        self.assertEqual((result["id"], result["error"]["code"]), ("queued", -32800))
        first.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "active"}})
        self.assertEqual(first.receive()["error"]["code"], -32800)
        second.call("get_state", request_id="after")
        self.assertEqual(second.receive()["id"], "after")
        self.assertFalse(any(item.get("name") == "must_not_run" for item in self.events()))

    def test_private_socket_permissions_and_capacity_do_not_evict_existing_workers(self):
        first = self.sdk()
        self.initialize(first)
        metadata = self.metadata()[0]
        path = Path(metadata["socket"])
        self.assertLess(len(str(path).encode()), 104)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        configuration = proxy.load_configuration(self.root, "b", "test", {})
        with patch.object(tool_worker, "MAX_WORKERS", 1), self.assertRaises(proxy.ProxyError):
            tool_worker.connect(configuration, "connection:" + str(uuid.uuid4()))
        self.assertTrue(proxy.runtime_live(metadata["process"], proxy.process_table()))

    def test_ignored_cancellation_ends_only_its_worker_and_does_not_hold_other_conversation_lock(self):
        first, second = self.sdk("a"), self.sdk("b")
        self.initialize(first)
        self.initialize(second)
        first.call("ignore_cancel", {"delay": 20}, "cancelled")
        self.wait_event("start")
        first.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "cancelled"}})
        second.call("get_state", request_id="after")
        self.assertEqual(first.receive(timeout=5)["error"]["code"], -32800)
        self.assertEqual(second.receive(timeout=5)["id"], "after")

    def test_reused_worker_pid_evidence_fails_closed_without_replacement_or_signals(self):
        session = str(uuid.uuid4())
        first = self.sdk("a", session)
        self.initialize(first)
        first.close()
        metadata = self.metadata()[0]
        path = self.root / "tools" / "workers" / "test" / (metadata["id"] + ".json")
        changed = copy.deepcopy(metadata)
        changed["process"]["procStart"] = "Thu Jan 1 00:00:00 1970"
        write_json(path, changed)
        configuration = proxy.load_configuration(self.root, "a", "test", {})
        try:
            with self.assertRaises(proxy.ProxyError):
                tool_worker.connect(configuration, "session:" + session)
            self.assertTrue(proxy.runtime_live(metadata["process"], proxy.process_table()))
            self.assertEqual(len([item for item in self.events() if item["event"] == "launched"]), 1)
        finally:
            write_json(path, metadata)

    def test_root_binding_mismatch_is_rejected_without_reusing_or_replacing_worker(self):
        session = str(uuid.uuid4())
        first = self.sdk("a", session)
        self.initialize(first)
        first.close()
        metadata = self.metadata()[0]
        changed = dict(metadata, rootBinding="wrong-root")
        path = self.root / "tools" / "workers" / "test" / (metadata["id"] + ".json")
        write_json(path, changed)
        try:
            configuration = proxy.load_configuration(self.root, "a", "test", {})
            with self.assertRaises(proxy.ProxyError):
                tool_worker.connect(configuration, "session:" + session)
            self.assertTrue(proxy.runtime_live(metadata["process"], proxy.process_table()))
        finally:
            write_json(path, metadata)

    def test_explicit_cleanup_rejects_owned_tabs_without_discard_and_stops_only_fake_worker(self):
        connection = self.sdk()
        self.initialize(connection)
        self.remember(connection, ["Owned-Tab"])
        metadata = self.metadata()[0]
        connection.close()
        time.sleep(0.1)
        with self.assertRaises(proxy.ProxyError):
            tool_worker.release_all(self.root)
        self.assertTrue(proxy.runtime_live(metadata["process"], proxy.process_table()))
        tool_worker.release_all(self.root, discard_owned_tabs=True, worker_id=metadata["id"], server="test")
        deadline = time.monotonic() + 3
        while proxy.runtime_live(metadata["process"], proxy.process_table()) and time.monotonic() < deadline:
            time.sleep(0.025)
        self.assertFalse(proxy.runtime_live(metadata["process"], proxy.process_table()))
        self.assertFalse(Path(metadata["socket"]).exists())

    def test_unused_disconnected_workers_expire_but_used_repl_state_never_expires(self):
        helper = self.root / "short-test-idle-helper"
        helper.mkdir()
        shutil.copyfile(Path(proxy.__file__), helper / "tool_proxy.py")
        worker_source = Path(tool_worker.__file__).read_text().replace("EMPTY_IDLE_SECONDS = 60.0", "EMPTY_IDLE_SECONDS = 1.0")
        (helper / "tool_worker.py").write_text(worker_source)
        first = self.sdk("a", helper=helper / "tool_proxy.py")
        self.initialize(first)
        empty_id = self.context(first)["workerId"]
        first.close()
        second = self.sdk("b", helper=helper / "tool_proxy.py")
        self.initialize(second)
        second.call("set_state", {"value": "used state survives"}, "set")
        second.receive()
        used_id = self.context(second)["workerId"]
        second.close()
        deadline = time.monotonic() + 4
        while any(item["id"] == empty_id for item in self.metadata()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(any(item["id"] == empty_id for item in self.metadata()))
        used = next(item for item in self.metadata() if item["id"] == used_id)
        time.sleep(1.1)
        self.assertTrue(proxy.runtime_live(used["process"], proxy.process_table()))

    def test_expired_blank_and_partial_handshakes_cannot_stop_used_worker(self):
        helper = self.root / "short-test-handshake-helper"
        helper.mkdir()
        shutil.copyfile(Path(proxy.__file__), helper / "tool_proxy.py")
        worker_source = Path(tool_worker.__file__).read_text().replace("HANDSHAKE_TIMEOUT = 5.0", "HANDSHAKE_TIMEOUT = 1.0")
        (helper / "tool_worker.py").write_text(worker_source)
        connection = self.sdk(helper=helper / "tool_proxy.py")
        self.initialize(connection)
        connection.call("set_state", {"page": "retained through handshake timeout"}, "set")
        original = connection.receive()["result"]
        metadata = self.metadata()[0]
        slow = []
        try:
            for partial in (b"", b'{"relayWorker":"attach"'):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(3)
                sock.connect(metadata["socket"])
                if partial:
                    sock.sendall(partial)
                slow.append(sock)
            for sock in slow:
                self.assertEqual(sock.recv(1), b"")
            self.assertTrue(proxy.runtime_live(metadata["process"], proxy.process_table()))
            connection.call("get_state", request_id="after-timeout")
            self.assertEqual(connection.receive()["result"], original)
            self.assertEqual(self.context(connection)["workerId"], metadata["id"])
            self.assertEqual(len([item for item in self.events() if item["event"] == "launched"]), 1)
        finally:
            for sock in slow:
                sock.close()


if __name__ == "__main__":
    unittest.main()
