"""Host/store.py: plan folders linked to the one Claude home, private JSON, and Claude Code's own config lock. These
cases came over with the code, from the old menu bar app's tests."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host import HostError, config, db as hostdb  # noqa: E402
from Host.plans import Plans  # noqa: E402
from Host.store import Store, atomic_json, find_claude, read_json, user_config_lock  # noqa: E402


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.default = self.root / "original"
        self.default.mkdir()
        self.store = Store(self.root / "relay", self.default)

    def tearDown(self):
        self.temp.cleanup()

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
        self.assertEqual(self.store.portable_conflicts(path), [])

    def test_profile_conflict_never_overwrites_existing_data(self):
        path = self.store.profiles / "b"
        path.mkdir(parents=True)
        (path / "projects").mkdir()
        (path / "projects" / "precious").write_text("keep")
        with self.assertRaises(HostError) as refused:
            self.store.prepare_profile("b")
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual((path / "projects" / "precious").read_text(), "keep")
        self.assertEqual(self.store.portable_conflicts(path), ["projects"])

    def test_ids_cannot_escape_private_root(self):
        with self.assertRaises(HostError) as refused:
            self.store.prepare_profile("../../escape")
        self.assertEqual((str(refused.exception), refused.exception.status),
                         ("A plan ID is letters, digits, - and _, up to 80 characters.", 400))
        self.assertFalse((self.root / "escape").exists())

    def test_json_is_written_privately_and_a_file_that_cant_be_read_is_kept(self):
        path = self.root / "relay" / "state.json"
        atomic_json(path, {"version": 1})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(read_json(path), {"version": 1})
        self.assertEqual(read_json(self.root / "missing.json", {}), {})
        path.write_text("{")
        with self.assertRaises(HostError):
            read_json(path)
        self.assertEqual(path.read_text(), "{")

    def test_the_claude_found_is_the_one_relay_claude_bin_names_with_its_links_resolved(self):
        binary = self.root / "bin" / "claude"
        binary.parent.mkdir()
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        link = self.root / "claude-link"
        link.symlink_to(binary)
        with patch.dict(os.environ, {"RELAY_CLAUDE_BIN": str(link)}):
            self.assertEqual(find_claude(), str(binary.resolve()))


class UserConfigLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.path = self.base / ".claude.json"
        self.lock = Path(str(self.path) + ".lock")
        atomic_json(self.path, {"oauthAccount": {"accountUuid": "private-test"}, "customFutureKey": True})

    def tearDown(self):
        self.temp.cleanup()

    def test_live_vendor_directory_lock_blocks_without_touching_file(self):
        self.lock.mkdir()
        before = self.path.read_bytes()
        with self.assertRaises(HostError) as caught:
            with user_config_lock(self.path, timeout=0.01):
                self.fail("A live vendor lock must not be ignored")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(before, self.path.read_bytes())
        self.assertTrue(self.lock.is_dir())

    def test_empty_stale_vendor_lock_can_be_recovered(self):
        self.lock.mkdir()
        os.utime(self.lock, (time.time() - 30, time.time() - 30))
        with user_config_lock(self.path):
            self.assertEqual(list(self.lock.iterdir()), [])
        self.assertFalse(self.lock.exists())

    def test_symlink_lock_is_not_removed_or_followed(self):
        target = self.base / "other"
        target.mkdir()
        self.lock.symlink_to(target)
        with self.assertRaises(HostError):
            with user_config_lock(self.path, timeout=0.01):
                self.fail("A symlink cannot be a vendor lock")
        self.assertTrue(self.lock.is_symlink())
        self.assertTrue(target.is_dir())

    def test_replaced_lock_aborts_before_writing_and_does_not_remove_new_owner(self):
        with user_config_lock(self.path) as verify:
            old = self.base / "retired-lock"
            self.lock.rename(old)
            self.lock.mkdir()
            with self.assertRaises(HostError):
                verify()
        self.assertTrue(self.lock.exists())


class PlanConfigUnderTheLockTests(unittest.TestCase):
    """A plan's .claude.json, which Relay changes under Claude Code's lock (Plans.configure), as test_config_file.py's
    cases did for the old app's MCP edits."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cfg = config.HostConfig(Path(self.temp.name).resolve()).ensure()
        self.plans = Plans(hostdb.HostDB(self.cfg.db_path), self.cfg)
        self.plan_dir = self.cfg.plan_dir("a")
        self.path = self.plan_dir / ".claude.json"
        self.lock = Path(str(self.path) + ".lock")
        atomic_json(self.path, {"oauthAccount": {"accountUuid": "private-test"}, "customFutureKey": True})

    def tearDown(self):
        self.temp.cleanup()

    def project(self, name):
        path = self.cfg.root / "projects" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def test_two_writers_merge_fresh_state_under_the_vendor_lock(self):
        projects = [self.project("first"), self.project("second")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda project: self.plans.trust(self.plan_dir, project), projects))
        data = read_json(self.path)
        self.assertEqual(set(data["projects"]), {str(p.resolve()) for p in projects})
        self.assertEqual(data["oauthAccount"], {"accountUuid": "private-test"})
        self.assertTrue(data["customFutureKey"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_failed_config_replace_leaves_original_and_releases_lock(self):
        before = self.path.read_bytes()
        with patch("Host.plans.atomic_json", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(OSError):
                self.plans.trust(self.plan_dir, self.project("demo"))
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(self.lock.exists())

    def test_commit_rechecks_lock_after_temporary_file_has_been_synced(self):
        latest = {"oauthAccount": {"accountUuid": "new-native-state"}, "mcpServers": {"native": {"command": "/native"}}}
        changed = False
        original_fsync = os.fsync

        def syncing(fd):
            nonlocal changed
            original_fsync(fd)
            # The first fsync is Relay's temporary copy of the config: Claude Code takes the lock and saves meanwhile.
            if not changed:
                changed = True
                self.lock.rename(self.cfg.root / "old-lock")
                self.lock.mkdir()
                atomic_json(self.path, latest)
        with patch("Host.store.os.fsync", side_effect=syncing):
            with self.assertRaises(HostError) as refused:
                self.plans.trust(self.plan_dir, self.project("demo"))
        self.assertEqual(refused.exception.status, 409)
        self.assertTrue(changed)
        self.assertEqual(read_json(self.path), latest)
        self.assertTrue(self.lock.exists())


if __name__ == "__main__":
    unittest.main()
