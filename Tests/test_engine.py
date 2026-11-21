import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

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
