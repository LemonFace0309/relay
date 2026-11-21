import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from desktop import DesktopStore, guard_prompt
from storage import RelayError, atomic_json, read_json


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.default = self.base / "claude"
        self.default.mkdir()
        self.original = self.base / "desktop-original"
        self.original.mkdir()
        self.account_uuid = str(uuid.uuid4())
        atomic_json(self.original / "config.json", {"lastKnownAccountUuid": self.account_uuid})
        atomic_json(self.base / ".claude.json", {"oauthAccount": {"accountUuid": self.account_uuid,
            "emailAddress": "a@example.test", "planDisplayName": "Max"}})
        self.store = DesktopStore(self.base / "relay", self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            self.store.initialize_desktop()
        self.target = self.store.add_desktop_account()
        target_uuid = str(uuid.uuid4())
        self.store.mutate(lambda s: [a.update(loggedIn=True, desktopAccountUuid=target_uuid, desktopObserved=True)
            for a in s["accounts"] if a["id"] == self.target["id"]])
        self.store.mutate(lambda s: [a.update(desktopPid=os.getpid()) for a in s["accounts"] if a["id"] == self.target["id"]])
        self.target = self.store.account(self.target["id"])
        self.cli_id = str(uuid.uuid4())
        self.message_uuid = str(uuid.uuid4())
        self.native_id = "local_" + str(uuid.uuid4())
        self.transcript = self.default / "projects" / "project" / (self.cli_id + ".jsonl")
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text(json.dumps({"type": "user", "sessionId": self.cli_id,
            "uuid": self.message_uuid, "promptId": str(uuid.uuid4()), "message": {"content": "hello"}}) + "\n")
        record = self.original / "claude-code-sessions" / self.account_uuid / str(uuid.uuid4()) / (self.native_id + ".json")
        atomic_json(record, {"sessionId": self.native_id, "cliSessionId": self.cli_id,
            "cwd": str(self.base), "model": "sonnet", "permissionMode": "plan"})
        self.source_record = record
        self.store.mutate(lambda s: [a.update(selectedSessionId=self.native_id) for a in s["accounts"] if a["id"] == "default"])
        self.store.install_guard()

    def tearDown(self):
        self.temp.cleanup()

    def prepare(self):
        with patch("desktop.desktop_version", return_value="5.11492.5"):
            return self.store.prepare_handoff("default", self.target["id"])["handoff"]

    def import_target_fixture(self, transaction):
        path = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"] / str(uuid.uuid4()) / (transaction["nativeSessionId"] + ".json")
        atomic_json(path, {"sessionId": transaction["nativeSessionId"], "cliSessionId": self.cli_id,
            "cwd": transaction["cwd"], "model": transaction.get("model"), "effort": transaction.get("effort"),
            "permissionMode": transaction.get("permissionMode")})
        return path

    def test_separate_official_profiles_share_memory_without_copying_auth(self):
        self.assertNotEqual(self.target["desktopProfileDir"], str(self.original))
        self.assertTrue((Path(self.target["configDir"]) / "projects").is_symlink())
        self.assertFalse((Path(self.target["desktopProfileDir"]) / "config.json").exists())
        self.assertNotIn("oauthAccount", read_json(Path(self.target["configDir"]) / ".claude.json", {}))

    def test_guard_preserves_existing_hooks_and_is_idempotent(self):
        settings = read_json(self.default / "settings.json", {})
        count = len(settings["hooks"]["UserPromptSubmit"])
        self.store.install_guard()
        self.assertEqual(len(read_json(self.default / "settings.json", {})["hooks"]["UserPromptSubmit"]), count)

    def test_remote_preflight_checks_idle_without_creating_a_handoff(self):
        before = self.store.state()
        with patch.object(self.store, 'live_cli', return_value=None) as checking:
            self.store.preflight_handoff('default', self.target['id'])
        checking.assert_called_once()
        self.assertFalse(self.store.guard_path.exists())
        self.assertEqual(self.store.state(), before)

    def test_provisioning_failure_returns_the_created_account_for_repair(self):
        count = len(self.store.state()['accounts'])
        with patch('shared_tools.provision_account', side_effect=RelayError('temporary config conflict')):
            account = self.store.add_desktop_account()
        self.assertEqual(len(self.store.state()['accounts']), count + 1)
        self.assertIsNotNone(self.store.account(account['id']))
        self.assertTrue(account['toolSetupIssue'])

    def test_remote_preflight_leaves_busy_session_and_connection_untouched(self):
        with patch.object(self.store, 'live_cli', side_effect=RelayError('Still working', retryable=True)):
            with self.assertRaises(RelayError) as caught:
                self.store.preflight_handoff('default', self.target['id'])
        self.assertTrue(caught.exception.retryable)
        self.assertFalse(self.store.guard_path.exists())

    def test_remote_switch_must_still_be_off_at_commit(self):
        import remote_access
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        self.store.mutate(lambda s: s.update(remoteAccess={'version': 1, 'enabled': True}))
        self.store.mutate(lambda s: s['accounts'][0].update(desktopPid=os.getpid(), desktopObserved=True))
        remote_access.record_observation(self.store, 'default', session_id=self.native_id,
            pid=os.getpid(), enabled=True)
        with patch('desktop.os.kill') as killing:
            with self.assertRaises(RelayError) as caught:
                self.store.commit_handoff(transaction['id'])
        self.assertTrue(caught.exception.retryable)
        self.assertFalse(any(call.args[1] == 15 for call in killing.call_args_list))
        self.assertEqual(read_json(self.store.guard_path)['phase'], 'preparing')

    def test_draft_appearing_during_import_prevents_retirement(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        self.store.mutate(lambda s: s['accounts'][0].update(unsentDraft=True))
        with self.assertRaises(RelayError) as caught:
            self.store.commit_handoff(transaction['id'])
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(read_json(self.store.guard_path)['phase'], 'preparing')

    def test_import_status_waits_for_the_saved_effort_value(self):
        source = read_json(self.source_record); source['effort'] = 'medium'; atomic_json(self.source_record, source)
        transaction = self.prepare()
        destination = self.import_target_fixture(transaction)
        record = read_json(destination); record.pop('effort', None); atomic_json(destination, record)
        pending = self.store.import_status(transaction['id'])['handoff']
        self.assertTrue(pending['importReady'])
        self.assertFalse(pending['settingsReady'])
        record['effort'] = 'medium'; atomic_json(destination, record)
        self.assertTrue(self.store.import_status(transaction['id'])['handoff']['settingsReady'])

    def test_remote_observation_is_invalid_after_source_selection_changes(self):
        import remote_access
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        self.store.mutate(lambda s: s.update(remoteAccess={'version': 1, 'enabled': True}))
        self.store.mutate(lambda s: s['accounts'][0].update(desktopPid=os.getpid(), desktopObserved=True,
            selectedSessionId='local_' + str(uuid.uuid4())))
        account = self.store.account('default')
        remote_access.record_observation(self.store, 'default', session_id=account['selectedSessionId'],
            pid=os.getpid(), enabled=False)
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction['id'])

    def test_guard_uses_an_immutable_helper_outside_the_application_bundle(self):
        import shlex
        settings = read_json(self.default / "settings.json", {})
        command = settings["hooks"]["UserPromptSubmit"][-1]["hooks"][0]["command"]
        helper = Path(shlex.split(command)[1])
        self.assertTrue(helper.is_file())
        self.assertTrue(str(helper).startswith(str(self.store.root / "integration")))
        self.assertEqual(helper.read_bytes(), (Path(__file__).resolve().parents[1] / "Engine/relay.py").read_bytes())

    def test_preparing_blocks_both_writers_but_never_unrelated_sessions(self):
        self.prepare()
        self.assertIn("Wait", guard_prompt(self.store, {"session_id": self.cli_id}))
        self.assertIsNone(guard_prompt(self.store, {"session_id": str(uuid.uuid4())}))

    def test_target_must_confirm_import_before_source_can_close(self):
        transaction = self.prepare()
        self.assertFalse(self.store.import_status(transaction["id"])["handoff"]["importReady"])
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])
        self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")
        self.import_target_fixture(transaction)
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["importReady"])

    def test_new_history_can_handoff_before_the_destination_sidebar_reloads(self):
        directory = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"] / str(uuid.uuid4())
        directory.mkdir(parents=True)
        self.store.observe({"accessibilityEnabled": True, "profiles": []})
        transaction = self.prepare()
        self.assertEqual(transaction["nativeSessionId"], "local_" + self.cli_id)
        path = directory / (transaction["nativeSessionId"] + ".json")
        # Claude's running manager imports through the resume URI, replacing
        # this not-yet-loaded catalog row under the same native identity.
        atomic_json(path, {"sessionId": transaction["nativeSessionId"], "cliSessionId": self.cli_id,
            "cwd": transaction["cwd"], "model": transaction["model"], "effort": transaction["effort"],
            "permissionMode": transaction["permissionMode"]})
        self.assertTrue(self.store.import_status(transaction["id"])["handoff"]["importReady"])
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_idle_third_account_observer_does_not_prevent_a_handoff(self):
        third = self.store.add_desktop_account()
        atomic_json(Path(third["configDir"]) / "sessions" / "observer.json", {
            "pid": os.getpid(), "procStart": "verified-start", "sessionId": self.cli_id,
            "entrypoint": "claude-desktop", "status": "idle"})
        with patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="verified-start")):
            transaction = self.prepare()
        self.assertEqual(transaction["phase"], "preparing")
        self.assertIn("Wait", guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_busy_third_account_observer_is_a_wait_condition(self):
        third = self.store.add_desktop_account()
        atomic_json(Path(third["configDir"]) / "sessions" / "observer.json", {
            "pid": os.getpid(), "procStart": "verified-start", "sessionId": self.cli_id,
            "entrypoint": "claude-desktop", "status": "busy"})
        with patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="verified-start")):
            with self.assertRaises(RelayError) as caught:
                self.prepare()
        self.assertTrue(caught.exception.retryable)

    def test_handoff_reuses_an_idle_destination_opened_from_shared_history(self):
        import subprocess
        start = subprocess.check_output(["/bin/ps", "-p", str(os.getpid()), "-o", "lstart="],
            env=dict(os.environ, TZ="UTC", LC_ALL="C"), text=True).strip()
        atomic_json(Path(self.target["configDir"]) / "sessions/writer.json", {
            "sessionId": self.cli_id, "pid": os.getpid(), "procStart": start,
            "entrypoint": "claude-desktop", "status": "idle"})
        self.assertEqual(self.prepare()["phase"], "preparing")

    def test_encrypted_code_environment_override_is_not_read_or_decrypted(self):
        atomic_json(Path(self.target["desktopProfileDir"]) / "ccd-environment-config.json", {"envVars": "opaque-encrypted-data"})
        with self.assertRaises(RelayError) as caught:
            self.prepare()
        self.assertIn("environment overrides", str(caught.exception))
        self.assertNotIn("opaque-encrypted-data", str(caught.exception))
        self.assertFalse(self.store.guard_path.exists())

    def test_exact_uuid_is_preserved_when_native_view_id_differs(self):
        transaction = self.prepare()
        recovery = Path(transaction["recoveryPath"])
        self.assertEqual(recovery.read_bytes(), self.transcript.read_bytes())
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o600)
        self.assertEqual(transaction["nativeSessionId"], "local_" + self.cli_id)
        self.assertNotEqual(transaction["nativeSessionId"], self.native_id)
        self.import_target_fixture(transaction)
        committed = self.store.commit_handoff(transaction["id"])["handoff"]
        self.assertEqual(committed["sessionId"], self.cli_id)
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIn("other Claude account", guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_cancel_restores_source_and_keeps_target_blocked(self):
        transaction = self.prepare()
        self.store.cancel_handoff(transaction["id"])
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_retry_can_reuse_its_own_guarded_idle_destination(self):
        first = self.prepare()
        self.import_target_fixture(first)
        self.store.cancel_handoff(first["id"])
        started = "Thu Nov 19 01:00:00 2026"
        atomic_json(Path(self.target["configDir"]) / "sessions" / "target.json",
            {"sessionId": self.cli_id, "pid": 424242, "procStart": started,
             "entrypoint": "claude-desktop", "status": "idle"})
        with patch("desktop.process_alive", return_value=True), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout=started)):
            retry = self.prepare()
        self.assertNotEqual(first["id"], retry["id"])
        self.assertEqual(retry["phase"], "preparing")

    def test_conversation_change_during_import_aborts_commit(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "assistant"}) + "\n")
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])

    def test_official_import_timestamp_touch_does_not_reject_unchanged_history(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        stat = self.transcript.stat()
        os.utime(self.transcript, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_same_size_history_edit_with_restored_timestamp_is_rejected(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        stat = self.transcript.stat()
        self.transcript.write_text(self.transcript.read_text().replace("hello", "other"))
        os.utime(self.transcript, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])

    def test_idle_billing_counter_append_does_not_invent_a_conversation_change(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "cost-state", "sessionId": self.cli_id, "totalCostUSD": 0}) + "\n")
            stream.write(json.dumps({"type": "last-prompt", "sessionId": self.cli_id, "lastPrompt": "hello"}) + "\n")
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_foreign_billing_record_cannot_bypass_history_validation(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with self.transcript.open("a") as stream:
            stream.write(json.dumps({"type": "cost-state", "sessionId": str(uuid.uuid4())}) + "\n")
        with self.assertRaises(RelayError):
            self.store.commit_handoff(transaction["id"])

    def test_native_shutdown_metadata_is_preserved_after_source_retirement(self):
        process = {"pid": 424242, "procStart": "Thu Nov 19 01:00:00 2026"}
        with patch.object(self.store, "live_cli", return_value=process):
            transaction = self.prepare()
        self.import_target_fixture(transaction)
        original = self.transcript.read_bytes()

        def closing(_pid, _signal):
            rows = [
                {"type": "last-prompt", "lastPrompt": "hello", "leafUuid": self.message_uuid},
                {"type": "custom-title", "customTitle": "Saved conversation"},
                {"type": "cost-state", "totalCostUSD": 0},
                {"type": "relocated", "relocatedCwd": str(self.base)},
                {"type": "agent-name", "agentName": "Test"},
                {"type": "atis-latch", "atis": "saved"},
                {"type": "bridge-session", "bridgeSessionId": "private-local-test",
                 "lastSequenceNum": 2, "ownerAccountUuid": self.account_uuid,
                 "ownerOrganizationUuid": str(uuid.uuid4())},
            ]
            with self.transcript.open("a") as stream:
                for row in rows:
                    stream.write(json.dumps(dict(row, sessionId=self.cli_id)) + "\n")

        with patch.object(self.store, "live_cli", return_value=process), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="/native/claude")), \
             patch("desktop.os.kill", side_effect=closing) as stopping, \
             patch("desktop.process_alive", return_value=False):
            result = self.store.commit_handoff(transaction["id"])
        self.assertEqual(result["handoff"]["phase"], "complete")
        stopping.assert_called_once_with(process["pid"], signal.SIGTERM)
        self.assertTrue(self.transcript.read_bytes().startswith(original))
        self.assertGreater(self.transcript.stat().st_size, len(original))

    def test_new_turn_flushed_on_exit_cannot_complete_the_move(self):
        process = {"pid": 424242, "procStart": "Thu Nov 19 01:00:00 2026"}
        with patch.object(self.store, "live_cli", return_value=process):
            transaction = self.prepare()
        self.import_target_fixture(transaction)

        def closing(_pid, _signal):
            with self.transcript.open("a") as stream:
                stream.write(json.dumps({"type": "assistant", "sessionId": self.cli_id,
                    "message": {"content": "new work"}}) + "\n")

        with patch.object(self.store, "live_cli", return_value=process), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout="/native/claude")), \
             patch("desktop.os.kill", side_effect=closing), \
             patch("desktop.process_alive", return_value=False):
            with self.assertRaises(RelayError):
                self.store.commit_handoff(transaction["id"])
        self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")

    def test_shutdown_metadata_cannot_hide_other_history_or_a_project_change(self):
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        original = self.transcript.read_bytes()
        for row in [
            {"type": "relocated", "sessionId": self.cli_id, "relocatedCwd": str(self.base / "other")},
            {"type": "agent-name", "sessionId": str(uuid.uuid4()), "agentName": "Other"},
            {"type": "custom-title", "sessionId": self.cli_id, "customTitle": "Title", "message": "turn"},
            {"type": "new-unknown-metadata", "sessionId": self.cli_id},
            {"type": [], "sessionId": self.cli_id},
            {"type": "custom-title", "sessionId": self.cli_id, "customTitle": {"message": "turn"}},
            {"type": "last-prompt", "sessionId": self.cli_id, "leafUuid": str(uuid.uuid4())},
        ]:
            with self.subTest(type=row["type"]):
                self.transcript.write_bytes(original + (json.dumps(row) + "\n").encode())
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)

    def test_checkpoint_cannot_reference_sidechain_progress_or_foreign_history(self):
        from desktop import verify_handoff_transcript
        original = self.transcript.read_bytes()
        for attributes in ({'isSidechain': True}, {'type': 'progress'}, {'sessionId': str(uuid.uuid4())}):
            with self.subTest(attributes=attributes):
                leaf = str(uuid.uuid4())
                record = dict({'type': 'assistant', 'sessionId': self.cli_id, 'uuid': leaf}, **attributes)
                self.transcript.write_bytes(original + (json.dumps(record) + '\n').encode())
                transaction = self.prepare()
                with self.transcript.open('a') as stream:
                    stream.write(json.dumps({'type': 'last-prompt', 'sessionId': self.cli_id, 'leafUuid': leaf}) + '\n')
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)
                self.store.cancel_handoff(transaction['id'])

    def test_source_branch_change_before_or_after_retirement_stops_the_move(self):
        target_record = None
        for after_stop in (False, True):
            with self.subTest(after_stop=after_stop):
                process = {'pid': 424242, 'procStart': 'Thu Nov 19 01:00:00 2026'}
                with patch.object(self.store, 'live_cli', return_value=process):
                    transaction = self.prepare()
                if target_record is None:
                    target_record = self.import_target_fixture(transaction)

                def change_branch(*_args):
                    record = read_json(self.source_record)
                    record['lastAssistantUuid'] = str(uuid.uuid4())
                    atomic_json(self.source_record, record)

                if not after_stop:
                    change_branch()
                with patch.object(self.store, 'live_cli', return_value=process), \
                     patch('desktop.subprocess.run', return_value=SimpleNamespace(stdout='/native/claude')), \
                     patch('desktop.os.kill', side_effect=change_branch) as stopping, \
                     patch('desktop.process_alive', return_value=False):
                    with self.assertRaises(RelayError):
                        self.store.commit_handoff(transaction['id'])
                self.assertEqual(stopping.call_count, int(after_stop))
                self.assertEqual(read_json(self.store.guard_path)['phase'], 'preparing')
                self.store.cancel_handoff(transaction['id'])

    def test_prepare_retains_the_original_remote_choice_for_crash_recovery(self):
        for enabled in (None, False, True):
            with self.subTest(enabled=enabled):
                with patch('desktop.desktop_version', return_value='5.11492.5'):
                    transaction = self.store.prepare_handoff('default', self.target['id'], enabled)['handoff']
                self.assertIs(transaction['sourceRemoteWasEnabled'], enabled)
                self.store.cancel_handoff(transaction['id'])
        for invalid in (1, 'true', {}):
            with self.assertRaises(RelayError):
                self.store.prepare_handoff('default', self.target['id'], invalid)

    def test_native_mode_flush_keeps_execution_and_permissions_separate(self):
        from desktop import verify_handoff_transcript
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        original = self.transcript.read_bytes()
        allowed = [{'type': 'mode', 'mode': 'normal'},
            {'type': 'permission-mode', 'permissionMode': transaction['permissionMode']}]
        self.transcript.write_bytes(original + b''.join((json.dumps(dict(row, sessionId=self.cli_id)) + '\n').encode()
            for row in allowed))
        self.assertEqual(self.store.commit_handoff(transaction['id'])['handoff']['phase'], 'complete')
        for row in [{'type': 'mode', 'mode': 'coordinator'}, {'type': 'mode', 'mode': 'plan'},
                    {'type': 'permission-mode', 'permissionMode': 'bypassPermissions'},
                    {'type': 'mode', 'mode': 'normal', 'extra': 'unexpected'}]:
            with self.subTest(row=row):
                self.transcript.write_bytes(original + (json.dumps(dict(row, sessionId=self.cli_id)) + '\n').encode())
                with self.assertRaises(RelayError):
                    verify_handoff_transcript(transaction)

    def test_round_trip_resolves_the_existing_native_view_from_its_cli_uuid(self):
        existing_native_id = "local_" + str(uuid.uuid4())
        path = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target["desktopAccountUuid"] / str(uuid.uuid4()) / (existing_native_id + ".json")
        atomic_json(path, {"sessionId": existing_native_id, "cliSessionId": self.cli_id,
            "cwd": str(self.base), "model": "sonnet", "permissionMode": "plan"})
        transaction = self.prepare()
        self.assertEqual(transaction["nativeSessionId"], existing_native_id)
        self.assertEqual(self.store.commit_handoff(transaction["id"])["handoff"]["phase"], "complete")

    def test_unknown_app_versions_and_background_jobs_do_not_move(self):
        with patch("desktop.desktop_version", return_value="999.0"):
            with self.assertRaises(RelayError):
                self.store.prepare_handoff("default", self.target["id"])
        self.store.mutate(lambda s: [a.update(backgroundWork=True) for a in s["accounts"] if a["id"] == "default"])
        with self.assertRaises(RelayError):
            self.prepare()

    def test_unsent_draft_in_either_profile_stays_intact_before_handoff(self):
        for account_id in ("default", self.target["id"]):
            self.store.mutate(lambda s: [a.update(unsentDraft=a["id"] == account_id) for a in s["accounts"]])
            with self.assertRaises(RelayError) as caught:
                self.prepare()
            self.assertIn("draft", str(caught.exception))
            self.assertFalse(self.store.guard_path.exists())

    def test_unknown_destination_bundle_version_blocks_before_a_guard_is_written(self):
        from desktop import APP
        owned = str(self.base / "Claude.app/Contents/MacOS/Claude")
        self.store.mutate(lambda s: [a.update(desktopExecutable=owned) for a in s["accounts"] if a["id"] == self.target["id"]])
        with patch("desktop.desktop_version", side_effect=lambda bundle=APP: "5.11492.5" if bundle == APP else "999.0"):
            with self.assertRaises(RelayError):
                self.store.prepare_handoff("default", self.target["id"])
        self.assertFalse(self.store.guard_path.exists())

    def test_conflicting_handoffs_never_replace_guard(self):
        first = self.prepare()
        with self.assertRaises(RelayError):
            self.prepare()
        self.assertEqual(read_json(self.store.guard_path)["id"], first["id"])

    def test_closed_target_cannot_create_a_blocking_guard(self):
        self.store.mutate(lambda s: [a.update(desktopPid=None) for a in s["accounts"]
            if a["id"] == self.target["id"]])
        with self.assertRaises(RelayError):
            self.prepare()
        self.assertFalse(self.store.guard_path.exists())
        self.assertIsNone(guard_prompt(self.store, {"session_id": self.cli_id}))

    def test_refresh_clears_readiness_for_an_exited_profile(self):
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            self.store.refresh_desktop()
        target = self.store.account(self.target["id"])
        self.assertIsNone(target["desktopPid"])
        self.assertFalse(target["desktopObserved"])

    def test_code_splash_without_an_account_identity_is_not_a_completed_login(self):
        self.store.mutate(lambda s: [a.update(desktopAccountUuid=None) for a in s["accounts"]
            if a["id"] == self.target["id"]])
        self.store.observe({"accessibilityEnabled": True, "profiles": [
            {"id": self.target["id"], "signedIn": True, "sessionId": None, "backgroundWork": False}]})
        target = self.store.account(self.target["id"])
        self.assertFalse(target["loggedIn"])
        self.assertFalse(target["desktopObserved"])

    def test_update_relaunch_without_profile_is_stopped_without_touching_original(self):
        owned = str(self.base / "app-bundles" / self.target["id"] / "Claude.app/Contents/MacOS/Claude")
        self.store.mutate(lambda s: [a.update(desktopExecutable=owned) for a in s["accounts"] if a["id"] == self.target["id"]])
        processes = [{"pid": 9991, "directory": None, "executable": owned},
                     {"pid": 9992, "directory": None, "executable": "/Applications/Claude.app/Contents/MacOS/Claude"}]
        with patch("desktop.desktop_processes", return_value=processes), patch("desktop.os.kill") as kill:
            self.store.refresh_desktop()
            kill.assert_called_once_with(9991, 15)
        target = self.store.account(self.target["id"])
        self.assertTrue(target["desktopIsolationError"])
        self.assertIsNone(target["desktopPid"])
        self.assertFalse(target["desktopObserved"])

    def test_correct_profile_restart_requires_a_fresh_observation(self):
        process = {"pid": 9993, "directory": self.target["desktopProfileDir"]}
        with patch("desktop.desktop_processes", return_value=[process]):
            self.store.refresh_desktop()
        target = self.store.account(self.target["id"])
        self.assertEqual(target["desktopPid"], 9993)
        self.assertFalse(target["desktopObserved"])

    def test_profile_update_pin_preserves_settings_and_does_not_select_third_party_mode(self):
        library = Path(self.target["desktopProfileDir"] + "-3p") / "configLibrary"
        applied = str(uuid.uuid4())
        atomic_json(library / "_meta.json", {"appliedId": applied, "other": "preserved"})
        atomic_json(library / (applied + ".json"), {"logLevel": "info"})
        self.store.pin_profile_updates(self.target)
        config = read_json(library / (applied + ".json"))
        self.assertEqual(config, {"logLevel": "info", "disableAutoUpdates": True})
        self.assertEqual(read_json(library / "_meta.json")["other"], "preserved")
        self.assertFalse((Path(self.target["desktopProfileDir"]) / "config.json").exists())

    def test_cached_remote_or_linked_conversations_cannot_be_adopted_as_local(self):
        original = read_json(self.source_record)
        for key in ("sshConfig", "wslConfig", "sshRemoteProcessId", "sshReattach", "remoteControlSpawn",
                    "spawnedFrom", "displayParentSessionId", "forkedFromSessionId"):
            with self.subTest(key=key):
                atomic_json(self.source_record, dict(original, **{key: "remote-or-linked"}))
                with self.assertRaises(RelayError):
                    self.prepare()
                self.assertFalse(self.store.guard_path.exists())

    def test_destination_settings_must_match_before_source_is_retired(self):
        source = read_json(self.source_record)
        source["effort"] = "high"
        atomic_json(self.source_record, source)
        transaction = self.prepare()
        path = self.import_target_fixture(transaction)
        matching = read_json(path)
        for key, value in (("cwd", str(self.base / "different-project")), ("model", "opus"),
                           ("effort", "low"), ("permissionMode", "bypassPermissions")):
            with self.subTest(key=key):
                atomic_json(path, dict(matching, **{key: value}))
                with patch("desktop.os.kill") as kill:
                    with self.assertRaises(RelayError):
                        self.store.commit_handoff(transaction["id"])
                    kill.assert_not_called()
                self.assertEqual(read_json(self.store.guard_path)["phase"], "preparing")

    def test_another_profile_terminal_writer_blocks_preparation(self):
        started = "Thu Nov 19 01:00:00 2026"
        atomic_json(Path(self.target["configDir"]) / "sessions" / "terminal.json",
            {"sessionId": self.cli_id, "pid": 424242, "procStart": started,
             "entrypoint": "cli", "status": "working"})
        with patch("desktop.process_alive", return_value=True), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout=started)), \
             patch("desktop.os.kill") as kill:
            with self.assertRaises(RelayError):
                self.prepare()
            kill.assert_not_called()
        self.assertFalse(self.store.guard_path.exists())

    def test_duplicate_destination_processes_cannot_become_permitted_writers(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        started = "Thu Nov 19 01:00:00 2026"
        for index in range(2):
            atomic_json(Path(self.target["configDir"]) / "sessions" / (str(index) + ".json"),
                {"sessionId": self.cli_id, "pid": 424242 + index, "procStart": started,
                 "entrypoint": "claude-desktop", "status": "idle"})
        with patch("desktop.process_alive", return_value=True), \
             patch("desktop.subprocess.run", return_value=SimpleNamespace(stdout=started)), \
             patch("desktop.os.kill") as kill:
            with self.assertRaises(RelayError):
                self.store.commit_handoff(transaction["id"])
            kill.assert_not_called()

    def test_reused_source_pid_is_not_the_original_process(self):
        pid = 424242
        process = {"start": "Thu Nov 19 01:00:00 2026", "stopped": False}
        path = self.default / "sessions" / "source.json"
        record = {"sessionId": self.cli_id, "pid": pid, "procStart": process["start"],
                  "entrypoint": "claude-desktop", "status": "idle"}
        atomic_json(path, record)

        def ps(arguments, **_kwargs):
            return SimpleNamespace(stdout=process["start"] if arguments[-1] == "lstart=" else "/fixture/claude")

        def stop(*_args):
            process["stopped"] = True

        with patch("desktop.process_alive", side_effect=lambda value: value == os.getpid() or (value == pid and not process["stopped"])), \
             patch("desktop.subprocess.run", side_effect=ps), patch("desktop.os.kill", side_effect=stop) as kill:
            transaction = self.prepare()
            self.import_target_fixture(transaction)
            process["start"] = "Thu Nov 19 02:00:00 2026"
            atomic_json(path, dict(record, procStart=process["start"]))
            with self.assertRaises(RelayError):
                self.store.commit_handoff(transaction["id"])
            kill.assert_not_called()

    def test_restart_repairs_guard_after_interrupted_commit_write(self):
        transaction = self.prepare()
        self.import_target_fixture(transaction)
        with patch.object(self.store, "save_session_guard", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.store.commit_handoff(transaction["id"])
        recovered = DesktopStore(self.store.root, self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            recovered.initialize_desktop()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNone(guard_prompt(recovered, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIsNotNone(guard_prompt(recovered, {"session_id": self.cli_id}))

    def test_restart_repairs_guard_after_interrupted_cancellation_write(self):
        transaction = self.prepare()
        with patch.object(self.store, "save_session_guard", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.store.cancel_handoff(transaction["id"])
        recovered = DesktopStore(self.store.root, self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            recovered.initialize_desktop()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.default)}):
            self.assertIsNone(guard_prompt(recovered, {"session_id": self.cli_id}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNotNone(guard_prompt(recovered, {"session_id": self.cli_id}))

    def test_corrupt_guard_blocks_only_its_own_session(self):
        self.prepare()
        path = self.store.root / "conversation-guards" / (self.cli_id + ".json")
        path.write_text("{")
        self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.cli_id}))
        self.assertIsNone(guard_prompt(self.store, {"session_id": str(uuid.uuid4())}))


if __name__ == "__main__":
    unittest.main()
