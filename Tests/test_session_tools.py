import calendar
import copy
from email.utils import parsedate
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from storage import Store, RelayError, atomic_json, read_json
import session_tools


OLD_START = "Thu Nov 19 07:00:00 2026"
NEW_START = "Thu Nov 19 08:00:00 2026"
CONFIGURED = calendar.timegm(parsedate("Thu Nov 19 07:30:00 2026"))
NOW = calendar.timegm(parsedate("Thu Nov 19 08:01:00 2026"))


class FakeClock:
    def __init__(self):
        self.elapsed = 0.0

    def sleep(self, seconds):
        self.elapsed += seconds


class FakeKernel:
    def __init__(self):
        self.processes = {}
        self.queries = []
        self.signals = []
        self.query_hook = None
        self.signal_error = None
        self.exit_on_signal = True
        self.replacement = None

    def run(self, arguments, **options):
        self.assert_ps(arguments, options)
        pid = int(arguments[arguments.index("-p") + 1])
        self.queries.append(pid)
        if self.query_hook:
            self.query_hook(pid, self.queries.count(pid))
        process = self.processes.get(pid)
        if process is None:
            return SimpleNamespace(returncode=1, stdout="")
        return SimpleNamespace(returncode=0, stdout=process["start"] + " " + process["executable"] + "\n")

    @staticmethod
    def assert_ps(arguments, options):
        if arguments[0] != "/bin/ps" or arguments[-1] != "lstart=,comm=" or "args" in " ".join(arguments):
            raise AssertionError("Only process executable/start metadata may be inspected")
        if options.get("env") != {"TZ": "UTC", "LC_ALL": "C", "PATH": "/usr/bin:/bin"}:
            raise AssertionError("Process inspection must not read or forward credential environment variables")
        if options.get("stderr") != subprocess.DEVNULL:
            raise AssertionError("Raw process errors must not be logged")

    def kill(self, pid, signum):
        self.signals.append((pid, signum))
        if signum != signal.SIGTERM:
            raise AssertionError("Only one SIGTERM is authorized")
        if self.signal_error:
            raise self.signal_error
        if self.replacement is not None:
            self.processes[pid] = self.replacement
        elif self.exit_on_signal:
            self.processes.pop(pid, None)


class SessionToolsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.default = self.base / "config-default"
        self.original = self.base / "desktop-original"
        self.default.mkdir()
        self.original.mkdir()
        self.store = Store(self.base / "relay", self.default)
        self.store.initialize()
        self.store.original_desktop = self.original
        self.store.guard_path = self.store.root / "handoff.json"
        self.saved_guards = []
        self.store.save_session_guard = lambda value: self.saved_guards.append(copy.deepcopy(value))
        self.session = str(uuid.uuid4())
        self.native = "local_" + str(uuid.uuid4())
        self.accounts = []
        for index, account_id in enumerate(("default", "target", "third")):
            config = self.default if account_id == "default" else self.store.profiles / account_id
            desktop = self.original if account_id == "default" else self.store.root / "desktop-profiles" / account_id
            config.mkdir(parents=True, exist_ok=True)
            desktop.mkdir(parents=True, exist_ok=True)
            identity = str(uuid.uuid4())
            gui_pid = 5000 + index
            self.accounts.append({"id": account_id, "label": account_id, "isDefault": account_id == "default",
                "configDir": str(config), "desktopProfileDir": str(desktop), "desktopAccountUuid": identity,
                "desktopPid": gui_pid, "desktopObserved": True, "loggedIn": True, "selectedSessionId": self.native,
                "toolsConfiguredAt": CONFIGURED, "toolsConfigurationGeneration": "a" * 64,
                "remoteControlObservation": {"version": 1, "sessionId": self.native, "pid": gui_pid,
                    "accountUuid": identity, "enabled": False, "connecting": False, "observedAt": NOW}})
        self.store.mutate(lambda state: state.update(accounts=self.accounts))
        self.transaction = {"id": "transaction-id", "phase": "preparing", "source": "default", "target": "target",
            "sessionId": self.session, "nativeSessionId": self.native, "sourcePid": 1001,
            "sourceProcStart": OLD_START, "targetAccountUuid": self.accounts[1]["desktopAccountUuid"],
            "targetToolsConfiguredAt": CONFIGURED, "targetToolsConfigurationGeneration": "a" * 64,
            "targetToolsNeedRefresh": True}
        self.save_transaction()
        self.kernel, self.clock = FakeKernel(), FakeClock()
        patches = [patch("session_tools.subprocess.run", self.kernel.run),
            patch("session_tools.os.kill", self.kernel.kill),
            patch("session_tools.time.monotonic", lambda: self.clock.elapsed),
            patch("session_tools.time.sleep", self.clock.sleep),
            patch("session_tools.time.time", lambda: NOW + self.clock.elapsed),
            patch("remote_access.process_alive", return_value=True)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def account(self, account_id="target"):
        return self.store.account(account_id)

    def change_account(self, account_id="target", **values):
        self.store.mutate(lambda state: [item.update(values) for item in state["accounts"] if item["id"] == account_id])

    def sdk(self, account_id="target"):
        return str(Path(self.account(account_id)["desktopProfileDir"]) /
            "claude-code/2.1.326/c4434d650cb3/claude.app/Contents/MacOS/claude")

    def runtime(self, account_id="target", pid=2001, start=OLD_START, session=None, status="idle",
                entrypoint="claude-desktop", name=None, executable=None, modified=None):
        path = Path(self.account(account_id)["configDir"]) / "sessions" / ((name or str(pid)) + ".json")
        atomic_json(path, {"sessionId": session or self.session, "pid": pid, "procStart": start,
            "entrypoint": entrypoint, "status": status})
        modified = NOW + self.clock.elapsed if modified is None else modified
        os.utime(path, (modified, modified))
        self.kernel.processes[pid] = {"start": start, "executable": executable or self.sdk(account_id)}
        return path

    def save_transaction(self):
        atomic_json(self.store.guard_path, self.transaction)

    def assert_blocked(self, operation, signalled=False):
        before = self.store.guard_path.read_bytes()
        with self.assertRaises(RelayError) as caught:
            operation()
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(self.store.guard_path.read_bytes(), before)
        if not signalled:
            self.assertEqual(self.kernel.signals, [])
        return caught.exception

    def refresh(self):
        return session_tools.refresh_target(self.store, self.transaction["id"])

    def test_no_configuration_stamp_skips_all_runtime_inspection(self):
        self.change_account(toolsConfiguredAt=None, toolsConfigurationGeneration=None)
        self.transaction.update(targetToolsConfiguredAt=None, targetToolsConfigurationGeneration=None)
        directory = Path(self.account()["configDir"]) / "sessions"
        directory.mkdir()
        (directory / "invalid.json").write_text("not-json")
        self.assertFalse(session_tools.needs_refresh(self.store, self.transaction))
        self.assertEqual(self.kernel.queries, [])

    def test_missing_fresh_and_stale_target_are_distinguished(self):
        self.assertFalse(session_tools.needs_refresh(self.store, self.transaction))
        self.runtime(start=NEW_START)
        self.assertFalse(session_tools.needs_refresh(self.store, self.transaction))
        self.runtime(start=OLD_START)
        self.assertTrue(session_tools.needs_refresh(self.store, self.transaction))
        self.assertEqual(self.kernel.signals, [])

    def test_stale_idle_target_only_is_retired_and_preparing_guard_is_preserved(self):
        self.runtime("default", 1001)
        self.runtime("third", 3001)
        self.runtime("target", 2001)
        self.runtime("target", 2002, session=str(uuid.uuid4()), status="working")
        self.runtime("third", 3002, session=str(uuid.uuid4()), status="working")
        result = self.refresh()
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])
        self.assertEqual(result["phase"], "preparing")
        self.assertTrue(result["targetToolsNeedRefresh"])
        self.assertEqual(result["targetToolsRetiredPid"], 2001)
        self.assertEqual(result["targetToolsRetiredProcStart"], OLD_START)
        self.assertEqual(read_json(self.store.guard_path), result)
        self.assertEqual(self.saved_guards, [result])
        self.assertNotIn(2002, self.kernel.queries)
        self.assertNotIn(3002, self.kernel.queries)
        self.assertTrue({1001, 3001, 2002, 3002}.issubset(self.kernel.processes))

    def test_default_profile_destination_uses_only_its_own_verified_sdk_root(self):
        self.transaction.update(source="target", target="default", sourcePid=2001,
            targetAccountUuid=self.account("default")["desktopAccountUuid"])
        self.save_transaction()
        self.runtime("default", 1001)
        self.runtime("target", 2001)
        self.refresh()
        self.assertEqual(self.kernel.signals, [(1001, signal.SIGTERM)])
        self.assertIn(2001, self.kernel.processes)

    def test_fresh_or_missing_target_is_an_idempotent_noop(self):
        before = self.store.guard_path.read_bytes()
        self.assertEqual(self.refresh(), self.transaction)
        self.runtime(start=NEW_START)
        self.assertEqual(self.refresh(), self.transaction)
        self.assertEqual(self.store.guard_path.read_bytes(), before)
        self.assertEqual(self.kernel.signals, [])

    def test_busy_or_terminal_matching_sessions_block_without_stopping_anyone(self):
        for account_id, status, entrypoint in (("target", "working", "claude-desktop"),
                ("target", "idle", "cli"), ("third", "working", "claude-desktop")):
            with self.subTest(account=account_id, status=status, entrypoint=entrypoint):
                path = self.runtime(account_id, 2001, status=status, entrypoint=entrypoint)
                self.assert_blocked(lambda: session_tools.needs_refresh(self.store, self.transaction))
                self.assert_blocked(self.refresh)
                path.unlink()
                self.kernel.processes.clear()

    def test_ambiguous_target_processes_are_refused(self):
        self.runtime(pid=2001)
        self.runtime(pid=2002)
        self.assert_blocked(self.refresh)

    def test_reused_pid_with_changed_start_time_is_never_signalled(self):
        self.runtime()
        self.kernel.processes[2001]["start"] = NEW_START
        self.assert_blocked(self.refresh)

    def test_gui_and_other_account_or_unmanaged_sdk_paths_are_never_signalled(self):
        for executable in ("/Applications/Claude.app/Contents/MacOS/Claude", self.sdk("default"),
                "/tmp/claude.app/Contents/MacOS/claude", self.sdk().replace("claude.app", "Claude.app")):
            with self.subTest(executable=executable):
                self.runtime(executable=executable)
                self.assert_blocked(self.refresh)
        self.runtime(pid=self.account()["desktopPid"], name="gui")
        self.assert_blocked(self.refresh)

    def test_remote_on_connecting_unknown_and_stale_observations_block(self):
        self.runtime()
        original = self.account()["remoteControlObservation"]
        for observation in (dict(original, enabled=True), dict(original, connecting=True), None,
                dict(original, observedAt=NOW - 6)):
            with self.subTest(observation=observation):
                self.change_account(remoteControlObservation=observation)
                self.assert_blocked(self.refresh)
        self.assertEqual(self.kernel.queries, [])

    def test_transaction_id_phase_selection_identity_and_scope_changes_block(self):
        self.runtime()
        self.assert_blocked(lambda: session_tools.refresh_target(self.store, "different-transaction"))
        self.transaction["phase"] = "complete"
        self.save_transaction()
        self.assert_blocked(self.refresh)
        self.transaction["phase"] = "preparing"
        self.save_transaction()
        original = self.account()
        for change in ({"selectedSessionId": "local_" + str(uuid.uuid4())}, {"desktopAccountUuid": str(uuid.uuid4())},
                {"configDir": str(self.default)}, {"desktopProfileDir": str(self.original)}, {"loggedIn": False}):
            with self.subTest(change=change):
                self.change_account(**change)
                self.assert_blocked(self.refresh)
                self.change_account(**original)

    def test_changed_configuration_generation_or_timestamp_blocks(self):
        self.runtime()
        self.change_account(toolsConfigurationGeneration="b" * 64)
        self.assert_blocked(self.refresh)
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, self.transaction))
        self.change_account(toolsConfigurationGeneration="a" * 64, toolsConfiguredAt=CONFIGURED + 1)
        self.assert_blocked(self.refresh)

    def test_commit_checks_captured_generation_even_without_sdk_refresh(self):
        self.transaction["targetToolsNeedRefresh"] = False
        session_tools.assert_target_fresh(self.store, self.transaction)
        self.assertEqual(self.kernel.queries, [])
        self.change_account(toolsConfigurationGeneration="b" * 64)
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, self.transaction))
        self.assertEqual(self.kernel.queries, [])

    def test_runtime_status_and_selection_are_rechecked_before_signal(self):
        path = self.runtime()
        def become_busy(_pid, query):
            if query == 1:
                atomic_json(path, dict(read_json(path), status="working"))
        self.kernel.query_hook = become_busy
        self.assert_blocked(self.refresh)
        self.runtime()
        self.kernel.queries.clear()
        def change_selection(_pid, query):
            if query == 1:
                self.change_account(selectedSessionId="local_" + str(uuid.uuid4()))
        self.kernel.query_hook = change_selection
        self.assert_blocked(self.refresh)

    def test_remote_state_and_kernel_start_are_rechecked_immediately_before_signal(self):
        self.runtime()
        original = self.account()["remoteControlObservation"]
        def remote_on(_pid, query):
            if query == 2:
                self.change_account(remoteControlObservation=dict(original, enabled=True))
        self.kernel.query_hook = remote_on
        self.assert_blocked(self.refresh)
        self.change_account(remoteControlObservation=original)
        self.kernel.queries.clear()
        def reuse(_pid, query):
            if query == 3:
                self.kernel.processes[2001]["start"] = NEW_START
        self.kernel.query_hook = reuse
        self.assert_blocked(self.refresh)

    def test_slow_exit_times_out_without_sigkill_and_keeps_guard_preparing(self):
        self.runtime()
        self.kernel.exit_on_signal = False
        self.assert_blocked(self.refresh, signalled=True)
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])
        self.assertGreaterEqual(self.clock.elapsed, 8)
        self.assertLessEqual(self.clock.elapsed, 8.001)
        self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")

    def test_pid_reuse_after_sigterm_finishes_wait_without_signalling_replacement(self):
        self.runtime()
        self.kernel.replacement = {"start": NEW_START, "executable": self.sdk()}
        result = self.refresh()
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])
        self.assertEqual(result["targetToolsRetiredPid"], 2001)
        self.assertEqual(self.kernel.processes[2001]["start"], NEW_START)

    def test_signal_permission_failure_preserves_guard_and_never_force_kills(self):
        self.runtime()
        self.kernel.signal_error = PermissionError("mocked kernel denial")
        self.assert_blocked(self.refresh, signalled=True)
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])

    def test_commit_waits_for_new_bound_sdk_not_a_native_catalog_row(self):
        session_tools.assert_target_fresh(self.store, {})
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, self.transaction))
        self.runtime()
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, self.transaction))
        refreshed = self.refresh()
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, refreshed), signalled=True)
        self.runtime(pid=2003, start=NEW_START, name="2001")
        session_tools.assert_target_fresh(self.store, refreshed)
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])

    def test_old_prewarmed_spare_is_fresh_after_native_claim_rewrites_runtime_binding(self):
        self.runtime()
        refreshed = self.refresh()
        marker = refreshed["targetToolsRefresh"]
        self.assertEqual(marker, {"retiredPid": 2001, "retiredProcStart": OLD_START,
            "startedAt": NOW, "completedAt": NOW, "generation": "a" * 64})
        self.runtime(pid=2003, start=OLD_START, name="2001", modified=NOW + 1)
        session_tools.assert_target_fresh(self.store, refreshed)
        self.assertEqual(self.refresh(), refreshed)
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])

    def test_spare_with_old_binding_mtime_or_original_identity_does_not_prove_refresh(self):
        self.runtime()
        refreshed = self.refresh()
        self.runtime(pid=2003, start=OLD_START, name="2001", modified=NOW - 1)
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, refreshed), signalled=True)
        self.assert_blocked(self.refresh, signalled=True)
        self.runtime(pid=2001, start=OLD_START, modified=NOW + 1)
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, refreshed), signalled=True)
        self.assertEqual(self.kernel.signals, [(2001, signal.SIGTERM)])

    def test_refresh_marker_cannot_override_changed_configuration_generation(self):
        self.runtime()
        refreshed = self.refresh()
        self.runtime(pid=2003, start=OLD_START, name="2001", modified=NOW + 1)
        self.change_account(toolsConfigurationGeneration="b" * 64)
        self.assert_blocked(lambda: session_tools.assert_target_fresh(self.store, refreshed), signalled=True)

    def test_symlinked_runtime_records_or_private_session_directory_are_refused(self):
        path = self.runtime()
        other = path.with_name("actual.record")
        path.rename(other)
        path.symlink_to(other)
        self.assert_blocked(self.refresh)
        path.unlink()
        directory = path.parent
        directory.rename(directory.with_name("runtime-original"))
        directory.symlink_to(directory.with_name("runtime-original"), target_is_directory=True)
        self.assert_blocked(self.refresh)


if __name__ == "__main__":
    unittest.main()
