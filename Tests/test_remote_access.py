import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from storage import Store, RelayError, atomic_json, read_json

try:
    import remote_access
except ModuleNotFoundError:
    remote_access = None


class RemoteAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.default = self.base / ".claude"
        self.default.mkdir()
        self.store = Store(self.base / "relay", self.default)
        self.store.initialize()
        self.original = self.base / "desktop-original"
        self.original.mkdir()
        self.second = self.base / "desktop-second"
        self.second.mkdir()
        other = self.store.prepare_profile("second")
        accounts = [self.account_fixture("default", self.default, self.original, True),
                    self.account_fixture("second", other, self.second, False)]
        self.store.mutate(lambda state: state.update(accounts=accounts,
            desktop={"version": "6.6395.1"}))
        atomic_json(self.default / "settings.json", {"permissions": {"allow": ["Read"]}})
        atomic_json(self.original / "claude_desktop_config.json", {
            "mcpServers": {"example": {"command": "example"}},
            "preferences": {"menuBarEnabled": True}})

    def tearDown(self):
        self.temp.cleanup()

    def support(self):
        if remote_access is None:
            self.fail("Native Remote Control configuration and safety support is missing.")
        return remote_access

    def account_fixture(self, account_id, config, desktop, is_default=False):
        return {"id": account_id, "label": account_id, "isDefault": is_default,
            "configDir": str(config), "desktopProfileDir": str(desktop),
            "desktopVersion": "6.6395.1", "desktopAccountUuid": str(uuid.uuid4()),
            "loggedIn": True, "desktopPid": None, "desktopObserved": False,
            "selectedSessionId": "local_" + str(uuid.uuid4())}

    def change(self, account_id, **values):
        self.store.mutate(lambda state: [account.update(values) for account in state["accounts"]
                                        if account["id"] == account_id])

    def live_account(self, account_id="default"):
        self.change(account_id, desktopPid=os.getpid(), desktopObserved=True)
        return self.store.account(account_id)

    def observe(self, enabled, now=100, **overrides):
        account = self.live_account()
        arguments = {"session_id": account["selectedSessionId"], "pid": os.getpid(),
                     "enabled": enabled, "now": now}
        arguments.update(overrides)
        return self.support().record_observation(self.store, "default", **arguments)

    def test_configures_native_controls_and_preserves_unrelated_settings(self):
        result = self.support().configure(self.store, True)
        settings = read_json(self.default / "settings.json")
        self.assertTrue(settings["remoteControlAtStartup"])
        self.assertEqual(settings["permissions"], {"allow": ["Read"]})
        for directory in (self.original, self.second):
            config = read_json(directory / "claude_desktop_config.json")
            self.assertTrue(config["preferences"]["ccRemoteControlDefaultEnabled"])
        original = read_json(self.original / "claude_desktop_config.json")
        self.assertEqual(original["mcpServers"], {"example": {"command": "example"}})
        self.assertTrue(original["preferences"]["menuBarEnabled"])
        self.assertTrue(result["enabled"])
        self.assertEqual(self.store.state()["remoteAccess"], {"version": 1, "enabled": True})

    def test_shared_cli_settings_symlink_survives_configuration(self):
        link = Path(self.store.account("second")["configDir"]) / "settings.json"
        self.support().configure(self.store, True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(read_json(link)["remoteControlAtStartup"], True)
        self.assertEqual((self.default / "settings.json").stat().st_mode & 0o777, 0o600)

    def test_does_not_overwrite_a_running_desktop_process_preferences(self):
        self.live_account()
        path = self.original / "claude_desktop_config.json"
        before = path.read_bytes()
        result = self.support().configure(self.store, True)
        self.assertEqual(path.read_bytes(), before)
        account = next(account for account in result["accounts"] if account["accountId"] == "default")
        self.assertTrue(account["desktopNeedsUI"])
        self.assertEqual(account["desktopConfigState"], "running")
        self.assertTrue(read_json(self.default / "settings.json")["remoteControlAtStartup"])

    def test_unknown_desktop_version_requires_native_settings_ui(self):
        self.change("second", desktopVersion="999.0.0")
        result = self.support().configure(self.store, True)
        self.assertFalse((self.second / "claude_desktop_config.json").exists())
        account = next(account for account in result["accounts"] if account["accountId"] == "second")
        self.assertEqual(account["desktopConfigState"], "unsupported-version")
        self.assertTrue(account["desktopNeedsUI"])

    def test_false_changes_future_defaults_without_claiming_to_disconnect_live_session(self):
        self.support().configure(self.store, True)
        self.observe(True)
        self.support().configure(self.store, False)
        result = self.support().status(self.store, "default", now=101)
        self.assertFalse(read_json(self.default / "settings.json")["remoteControlAtStartup"])
        self.assertEqual(result["runtime"]["state"], "connected")
        self.assertTrue(result["runtime"]["handoffBlocked"])

    def test_new_accounts_receive_the_saved_preference_without_another_account_identity(self):
        self.support().configure(self.store, True)
        config = self.store.prepare_profile("third")
        desktop = self.base / "desktop-third"
        desktop.mkdir()
        third = self.account_fixture("third", config, desktop)
        self.store.mutate(lambda state: state["accounts"].append(third))
        self.support().provision_account(self.store, "third")
        native = read_json(desktop / "claude_desktop_config.json")
        self.assertEqual(native, {"preferences": {"ccRemoteControlDefaultEnabled": True}})
        self.assertNotIn("oauthAccount", read_json(config / ".claude.json"))

    def test_provisioning_without_a_saved_policy_leaves_vendor_files_untouched(self):
        before = (self.original / "claude_desktop_config.json").read_bytes()
        self.support().provision_account(self.store, "default")
        self.assertEqual((self.original / "claude_desktop_config.json").read_bytes(), before)
        self.assertNotIn("remoteControlAtStartup", read_json(self.default / "settings.json"))

    def test_provisioning_rejects_a_desktop_profile_borrowed_from_another_account(self):
        self.support().configure(self.store, True)
        path = self.original / "claude_desktop_config.json"
        before = path.read_bytes()
        self.change("second", desktopProfileDir=str(self.original))
        with self.assertRaises(RelayError):
            self.support().provision_account(self.store, "second")
        self.assertEqual(path.read_bytes(), before)

    def test_malformed_config_fails_preflight_before_changing_any_preference(self):
        invalid = self.second / "claude_desktop_config.json"
        invalid.write_text('{"preferences": ["private-value"]}')
        cli_before = (self.default / "settings.json").read_bytes()
        desktop_before = (self.original / "claude_desktop_config.json").read_bytes()
        with self.assertRaises(RelayError) as raised:
            self.support().configure(self.store, True)
        self.assertNotIn("private-value", str(raised.exception))
        self.assertEqual((self.default / "settings.json").read_bytes(), cli_before)
        self.assertEqual((self.original / "claude_desktop_config.json").read_bytes(), desktop_before)
        self.assertNotIn("remoteAccess", self.store.state())

    def test_invalid_enabled_value_cannot_silently_enable_remote_access(self):
        with self.assertRaises(RelayError):
            self.support().configure(self.store, "false")
        with self.assertRaises(RelayError):
            self.support().configure(self.store, 1)
        self.assertNotIn("remoteAccess", self.store.state())

    def test_user_disable_remote_control_policy_is_never_relaxed(self):
        atomic_json(self.default / "settings.json", {"disableRemoteControl": True})
        self.support().configure(self.store, True)
        self.assertTrue(read_json(self.default / "settings.json")["disableRemoteControl"])
        self.assertTrue(self.support().status(self.store, "default")["disabledByUserSettings"])

    def test_status_reads_legacy_cli_fallback_without_rewriting_it(self):
        path = self.base / ".claude.json"
        atomic_json(path, {"remoteControlAtStartup": False, "oauthAccount": {"private": "secret"}})
        before = path.read_bytes()
        result = self.support().status(self.store, "default")
        self.assertFalse(result["cliAtStartup"])
        self.assertEqual(result["cliSettingSource"], "legacy")
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("secret", json.dumps(result))

    def test_explicit_desktop_choice_overrides_cli_default_in_status(self):
        atomic_json(self.default / "settings.json", {"remoteControlAtStartup": True})
        atomic_json(self.original / "claude_desktop_config.json", {
            "preferences": {"ccRemoteControlDefaultEnabled": False}})
        result = self.support().status(self.store, "default")
        self.assertTrue(result["cliAtStartup"])
        self.assertFalse(result["desktopAtStartup"])
        self.assertEqual(result["desktopPreferenceSource"], "desktop")

    def test_historical_bridge_bindings_never_count_as_an_active_connection(self):
        directory = self.original / "claude-code-sessions"
        directory.mkdir()
        atomic_json(directory / "saved.json", {"bridgeSessionIds": ["private-bridge"],
            "bridgeSessionUrl": "https://example.test/private", "remoteControlUserEnabled": True})
        self.live_account()
        result = self.support().status(self.store, "default")
        self.assertEqual(result["runtime"]["state"], "unknown")
        self.assertTrue(result["runtime"]["handoffBlocked"])
        self.assertNotIn("private-bridge", json.dumps(result))
        self.assertNotIn("example.test", json.dumps(result))

    def switchless(self, *lines, steered=False, account_id="default"):
        """An account on a Claude build that hides its Remote Control switch (6.28899.x)."""
        self.change(account_id, desktopVersion="6.28899.6")
        self.live_account(account_id)
        account = self.store.account(account_id)
        record = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"] / str(uuid.uuid4())
        atomic_json(record / (account["selectedSessionId"] + ".json"),
                    {"sessionId": account["selectedSessionId"], "steeredByRemoteClient": steered})
        log = self.base / "remote-control.log"
        log.write_text("".join(line + "\n" for line in lines))
        return patch.object(self.support(), "REMOTE_CONTROL_LOG", log)

    def state_line(self, sessions, age=0):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - age))
        return (stamp + ".014 [info] state offline → serving trigger=tick intent=on served=2 registering=0 "
                "failed=0 excluded=0 limited=30 missing=0 sessions=%d lastError=network" % sessions)

    def test_switchless_claude_is_cleared_by_a_current_no_phone_log_line(self):
        with self.switchless(self.state_line(0)):
            self.support().assert_handoff_safe(self.store, "default")

    def test_switchless_claude_blocks_when_its_log_shows_a_phone(self):
        with self.switchless(self.state_line(0, age=5), self.state_line(1)):
            with self.assertRaises(RelayError) as raised:
                self.support().assert_handoff_safe(self.store, "default")
        self.assertIn("phone", str(raised.exception))

    def test_switchless_claude_blocks_on_a_log_line_from_before_the_app_started(self):
        with self.switchless(self.state_line(0, age=40 * 86400)):
            with self.assertRaises(RelayError):
                self.support().assert_handoff_safe(self.store, "default")

    def test_switchless_claude_blocks_without_a_log(self):
        with self.switchless():
            (self.base / "remote-control.log").unlink()
            with self.assertRaises(RelayError):
                self.support().assert_handoff_safe(self.store, "default")

    def test_switchless_claude_blocks_a_conversation_steered_from_a_phone(self):
        with self.switchless(self.state_line(0), steered=True):
            with self.assertRaises(RelayError) as raised:
                self.support().assert_handoff_safe(self.store, "default")
        self.assertIn("phone", str(raised.exception))

    def test_switchless_claude_blocks_when_two_running_apps_share_the_log(self):
        self.change("second", desktopVersion="6.28899.6")
        self.live_account("second")
        with self.switchless(self.state_line(0)):
            with self.assertRaises(RelayError):
                self.support().assert_handoff_safe(self.store, "default")

    def test_fresh_off_observation_permits_handoff_for_only_the_same_session(self):
        self.observe(False)
        self.support().assert_handoff_safe(self.store, "default", now=101)
        self.change("default", selectedSessionId="local_" + str(uuid.uuid4()))
        with self.assertRaises(RelayError):
            self.support().assert_handoff_safe(self.store, "default", now=101)

    def test_connected_and_connecting_native_sessions_block_handoff(self):
        for enabled, connecting, expected in ((True, False, "connected"), (False, True, "connecting")):
            with self.subTest(expected=expected):
                self.observe(enabled, connecting=connecting)
                result = self.support().status(self.store, "default", now=101)
                self.assertEqual(result["runtime"]["state"], expected)
                with self.assertRaises(RelayError) as raised:
                    self.support().assert_handoff_safe(self.store, "default", now=101)
                self.assertIn("Remote Control", str(raised.exception))

    def test_unknown_or_stale_reading_cannot_authorize_handoff(self):
        with self.assertRaises(RelayError):
            self.support().assert_handoff_safe(self.store, "default", now=100)
        self.observe(False)
        for now in (99, 106):
            with self.subTest(now=now), self.assertRaises(RelayError):
                self.support().assert_handoff_safe(self.store, "default", now=now)

    def test_restarted_or_changed_account_cannot_reuse_an_old_off_reading(self):
        self.observe(False)
        for change in ({"desktopPid": None}, {"desktopPid": os.getpid(), "desktopObserved": False},
                       {"desktopObserved": True, "desktopAccountUuid": str(uuid.uuid4())}):
            self.change("default", **change)
            with self.subTest(change=change), self.assertRaises(RelayError):
                self.support().assert_handoff_safe(self.store, "default", now=101)

    def test_observation_rejects_another_process_session_and_non_boolean_switch(self):
        account = self.live_account()
        for overrides in ({"pid": os.getpid() + 100000},
                          {"session_id": "local_" + str(uuid.uuid4())}, {"enabled": "off"}):
            arguments = {"enabled": False, "pid": os.getpid(),
                "session_id": account["selectedSessionId"], "now": 100}
            arguments.update(overrides)
            with self.subTest(overrides=overrides), self.assertRaises(RelayError):
                self.support().record_observation(self.store, "default", **arguments)
        self.assertNotIn("remoteControlObservation", self.store.account("default"))

    def test_missing_switch_clears_a_previous_off_reading(self):
        self.observe(False)
        self.observe(None, now=101)
        self.assertEqual(self.support().status(self.store, "default", now=101)["runtime"]["state"], "unknown")

    def test_status_never_claims_phone_or_account_eligibility_was_verified(self):
        result = self.support().status(self.store)
        self.assertFalse(result["phoneVerified"])
        for account in result["accounts"]:
            self.assertEqual(account["eligibility"], "native-check-required")
            self.assertNotIn("desktopAccountUuid", account)


if __name__ == "__main__":
    unittest.main()
