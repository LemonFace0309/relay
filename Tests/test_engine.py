import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
import storage


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.default = self.root / "original"
        self.default.mkdir()
        self.store = storage.Store(self.root / "relay", self.default)

    def tearDown(self):
        self.temp.cleanup()

    def account(self, id="a", **kwargs):
        return dict(id=id, label=id, configDir=str(self.default), loggedIn=True,
                    email=id + "@example.test", subscriptionType="max", **kwargs)

    def test_profile_shares_transcript_and_memory_but_not_login(self):
        (self.default / "projects" / "demo" / "memory").mkdir(parents=True)
        (self.default / "projects" / "demo" / "memory" / "MEMORY.md").write_text("remember")
        (self.default / ".credentials.json").write_text("secret")
        (self.default.parent / ".claude.json").write_text(json.dumps({
            "oauthAccount": {"emailAddress": "private@example.test"},
            "mcpServers": {"local": {"command": "true"}}, "hasCompletedOnboarding": True}))
        path = self.store.prepare_profile("b")
        self.assertEqual((path / "projects" / "demo" / "memory" / "MEMORY.md").read_text(), "remember")
        self.assertFalse((path / ".credentials.json").exists())
        self.assertFalse((path / ".claude.json").is_symlink())
        self.assertNotIn("oauthAccount", json.loads((path / ".claude.json").read_text()))
        self.assertFalse((path / "sessions").is_symlink())

    def test_profile_conflict_never_overwrites_existing_data(self):
        path = self.store.profiles / "b"
        path.mkdir(parents=True)
        (path / "projects").mkdir()
        (path / "projects" / "precious").write_text("keep")
        with self.assertRaises(storage.RelayError):
            self.store.prepare_profile("b")
        self.assertEqual((path / "projects" / "precious").read_text(), "keep")

    def test_unknown_and_past_reset_are_not_zero(self):
        self.assertIsNone(storage.remaining({}, time.time()))
        self.assertIsNone(storage.remaining({"five_hour": {"used_percentage": 100,
            "resets_at": time.time() - 1}}, time.time()))

    def test_both_windows_block_candidate_and_no_account_is_retried(self):
        now = time.time()
        state = {"accounts": [self.account("a"), self.account("b"), self.account("c")],
                 "preferredAccountId": "b"}
        usage = {"b": {"seven_day": {"used_percentage": 100, "resets_at": now + 300}}}
        self.assertEqual(storage.choose_account(state, usage, {"a"}, now)["id"], "c")
        self.assertIsNone(storage.choose_account(state, usage, {"a", "c"}, now))

    def test_duplicate_and_expired_auth_are_never_routed(self):
        state = {"accounts": [self.account("a", duplicateOf="x"),
                              dict(self.account("b"), loggedIn=False)]}
        self.assertIsNone(storage.choose_account(state, {}, set(), time.time()))

    def test_usage_sanitizes_untrusted_numbers_and_keeps_missing_unknown(self):
        a = self.account()
        self.store.write_usage(a, {"session_id": "x", "rate_limits": {
            "five_hour": {"used_percentage": 230, "resets_at": time.time() + 50},
            "seven_day": {"used_percentage": float("nan")}}})
        data = storage.read_json(self.store.usage / "a.json", {})
        self.assertEqual(data["five_hour"]["used_percentage"], 100)
        self.assertNotIn("seven_day", data)
        self.assertNotIn("email", data)

    def test_absent_rate_limits_does_not_destroy_previous_snapshot(self):
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {
            "used_percentage": 25, "resets_at": time.time() + 40}}})
        self.store.write_usage(self.account(), {"model": {"display_name": "test"}})
        self.assertEqual(storage.read_json(self.store.usage / "a.json", {})["five_hour"]["used_percentage"], 25)

    def usage(self):
        return storage.read_json(self.store.usage / "a.json", {})

    def test_one_window_reading_keeps_the_other_live_window(self):
        # Claude's Usage control names one window at a time. A 5-hour reading
        # must not erase a weekly limit that is still in force.
        now = time.time()
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": now + 3600}}})
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {
            "used_percentage": 9, "resets_at": now + 600}}})
        self.assertEqual(self.usage()["seven_day"]["used_percentage"], 100)
        self.assertEqual(self.usage()["five_hour"]["used_percentage"], 9)

    def test_one_window_reading_drops_an_expired_window(self):
        now = time.time()
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": now - 1}}})
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 9}}})
        self.assertNotIn("seven_day", self.usage())

    def test_window_without_a_reset_time_is_kept_while_recent(self):
        now = time.time()
        storage.atomic_json(self.store.usage / "a.json", {"accountId": "a", "updatedAt": now - 60,
            "seven_day": {"used_percentage": 100, "observedAt": now - 60}})
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 9}}})
        self.assertEqual(self.usage()["seven_day"]["used_percentage"], 100)

    def test_window_without_a_reset_time_is_dropped_once_old(self):
        now = time.time()
        storage.atomic_json(self.store.usage / "a.json", {"accountId": "a", "updatedAt": now - 1200,
            "seven_day": {"used_percentage": 100}})
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 9}}})
        self.assertNotIn("seven_day", self.usage())

    def test_carried_window_expires_when_it_is_not_seen_again(self):
        # Review finding: a carried weekly 100% hid an early reset for days.
        now = time.time()
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": now + 5 * 86400}}})
        with patch("storage.time.time", return_value=now + 1000):
            self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 9}}})
        self.assertNotIn("seven_day", self.usage())

    def test_window_saved_without_an_observation_time_does_not_live_forever(self):
        # Files written before observedAt existed must age out too.
        now = time.time()
        storage.atomic_json(self.store.usage / "a.json", {"accountId": "a", "updatedAt": now - 60,
            "seven_day": {"used_percentage": 100}})
        # Readings arrive every few seconds; each one rewrites the file's updatedAt.
        for later in (0, 600, 1200):
            with patch("storage.time.time", return_value=now + later):
                self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 9}}})
        self.assertNotIn("seven_day", self.usage())

    def test_new_reading_of_the_same_window_replaces_it(self):
        now = time.time()
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": now + 3600}}})
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {
            "used_percentage": 3, "resets_at": now + 7 * 86400}}})
        self.assertEqual(self.usage()["seven_day"]["used_percentage"], 3)

    def test_empty_rate_limits_still_means_the_windows_reset(self):
        now = time.time()
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {
            "used_percentage": 100, "resets_at": now + 3600}}})
        self.store.write_usage(self.account(), {"rate_limits": {}})
        self.assertNotIn("seven_day", self.usage())
        self.assertTrue(self.usage().get("windowsUnknown"))

    def dialog(self, five=None, week=None, at=None):
        """A reading of Claude's Usage dialog: every window it lists, with what it showed."""
        limits = {}
        if five is not None:
            limits["five_hour"] = five
        if week is not None:
            limits["seven_day"] = week
        with patch("storage.time.time", return_value=at or time.time()):
            self.store.write_usage(self.account(), {"rate_limits": limits, "listed": sorted(limits)})

    def test_usage_dialog_windows_stay_on_show_until_they_reset_but_stop_steering_switches(self):
        now = time.time()
        self.dialog(five={"used_percentage": 0}, week={"used_percentage": 73, "resets_at": now + 6 * 86400}, at=now)
        self.assertEqual(self.usage()["listed"], ["five_hour", "seven_day"])
        with patch("storage.time.time", return_value=now + 7200):
            self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 10}}})
        usage = self.usage()
        self.assertEqual(usage["five_hour"]["used_percentage"], 10)
        # Two hours on, the weekly reading no longer counts towards switching, but the panel can still show it.
        self.assertNotIn("seven_day", usage)
        self.assertEqual(usage["dialog"]["seven_day"]["used_percentage"], 73)
        self.assertEqual(usage["dialog"]["seven_day"]["observedAt"], now)
        self.assertEqual(usage["listed"], ["five_hour", "seven_day"])

    def test_usage_dialog_window_is_dropped_once_it_resets(self):
        now = time.time()
        self.dialog(week={"used_percentage": 100, "resets_at": now + 3600}, at=now)
        self.assertEqual(self.usage()["dialog"]["seven_day"]["used_percentage"], 100)
        with patch("storage.time.time", return_value=now + 7200):
            self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {"used_percentage": 4}}})
        self.assertNotIn("seven_day", self.usage().get("dialog", {}))

    def test_a_window_the_usage_dialog_did_not_list_clears_the_list_when_claude_shows_it(self):
        self.dialog(week={"used_percentage": 36})
        self.assertEqual(self.usage()["listed"], ["seven_day"])
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {"used_percentage": 37}}})
        self.assertEqual(self.usage()["listed"], ["seven_day"])
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {"used_percentage": 5}}})
        self.assertNotIn("listed", self.usage())

    def test_a_usage_dialog_list_must_match_what_it_read(self):
        # A list naming a window the reading lacks, or an unknown one, isn't a dialog reading.
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {"used_percentage": 36}},
                                                "listed": ["five_hour", "seven_day"]})
        self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {"used_percentage": 36}},
                                                "listed": ["seven_day", "credits"]})
        self.assertNotIn("listed", self.usage())
        self.assertNotIn("dialog", self.usage())
        self.dialog(week={"used_percentage": 36})
        self.assertEqual(self.usage()["listed"], ["seven_day"])

    def test_a_dialog_five_hour_window_without_a_reset_shows_for_five_hours_at_most(self):
        # "Starts with your first message": no reset time, and no use showing it once a window could have come and gone.
        now = time.time()
        self.dialog(five={"used_percentage": 0}, week={"used_percentage": 10, "resets_at": now + 5 * 86400}, at=now)
        with patch("storage.time.time", return_value=now + 4 * 3600):
            self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {"used_percentage": 11}}})
        self.assertIn("five_hour", self.usage()["dialog"])
        with patch("storage.time.time", return_value=now + 6 * 3600):
            self.store.write_usage(self.account(), {"rate_limits": {"seven_day": {"used_percentage": 12}}})
        self.assertNotIn("five_hour", self.usage()["dialog"])
        self.assertIn("seven_day", self.usage()["dialog"])

    def test_a_full_dialog_read_drops_a_window_it_does_not_list(self):
        # Switching must not keep using a 5-hour window the panel says the account doesn't have.
        now = time.time()
        self.store.write_usage(self.account(), {"rate_limits": {"five_hour": {
            "used_percentage": 50, "resets_at": now + 3600}}})
        self.dialog(week={"used_percentage": 36})
        self.assertNotIn("five_hour", self.usage())
        self.assertEqual(self.usage()["listed"], ["seven_day"])

    def test_atomic_private_storage_and_corruption_is_visible(self):
        self.store.initialize()
        self.assertEqual(self.store.state_path.stat().st_mode & 0o777, 0o600)
        self.store.state_path.write_text("{")
        with self.assertRaises(storage.RelayError):
            self.store.state()

    def test_ids_cannot_escape_private_root(self):
        with self.assertRaises(storage.RelayError):
            self.store.prepare_profile("../../escape")


if __name__ == "__main__":
    unittest.main()
