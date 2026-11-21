from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Engine'))
from config_file import user_config_lock, update_mcp_entry
from storage import Store, RelayError, atomic_json, read_json


class UserConfigLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.store = Store(self.base / 'relay', self.base / 'claude')
        self.store.initialize()
        self.path = self.base / '.claude.json'
        self.lock = Path(str(self.path) + '.lock')
        atomic_json(self.path, {'oauthAccount': {'accountUuid': 'private-test'}, 'customFutureKey': True})

    def tearDown(self):
        self.temp.cleanup()

    def test_live_vendor_directory_lock_blocks_without_touching_file(self):
        self.lock.mkdir()
        before = self.path.read_bytes()
        with self.assertRaises(RelayError) as caught:
            with user_config_lock(self.path, timeout=0.01):
                self.fail('A live vendor lock must not be ignored')
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(before, self.path.read_bytes())
        self.assertTrue(self.lock.is_dir())

    def test_empty_stale_vendor_lock_can_be_recovered(self):
        self.lock.mkdir()
        os.utime(self.lock, (time.time() - 30, time.time() - 30))
        with user_config_lock(self.path):
            self.assertEqual(list(self.lock.iterdir()), [])
        self.assertFalse(self.lock.exists())

    def test_symlink_lock_is_not_removed_or_followed(self):
        target = self.base / 'other'
        target.mkdir()
        self.lock.symlink_to(target)
        with self.assertRaises(RelayError):
            with user_config_lock(self.path, timeout=0.01):
                self.fail('A symlink cannot be a vendor lock')
        self.assertTrue(self.lock.is_symlink())
        self.assertTrue(target.is_dir())

    def test_replaced_lock_aborts_before_writing_and_does_not_remove_new_owner(self):
        with user_config_lock(self.path) as verify:
            old = self.base / 'retired-lock'
            self.lock.rename(old)
            self.lock.mkdir()
            with self.assertRaises(RelayError):
                verify()
        self.assertTrue(self.lock.exists())

    def test_two_writers_merge_fresh_state_under_the_vendor_lock(self):
        def writing(name):
            update_mcp_entry(self.store, self.path, 'default', name, {'command': '/local/' + name}, expected=None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(writing, ('first', 'second')))
        data = read_json(self.path)
        self.assertEqual(set(data['mcpServers']), {'first', 'second'})
        self.assertEqual(data['oauthAccount'], {'accountUuid': 'private-test'})
        self.assertTrue(data['customFutureKey'])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_failed_config_replace_leaves_original_and_releases_lock(self):
        before = self.path.read_bytes()
        def replacing(path, value, **kwargs):
            if path == self.path:
                raise OSError('simulated disk failure')
            atomic_json(path, value)
        with patch('config_file.atomic_json', side_effect=replacing):
            with self.assertRaises(OSError):
                update_mcp_entry(self.store, self.path, 'default', 'example', {'command': '/local/example'})
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(self.lock.exists())

    def test_commit_rechecks_lock_after_temporary_file_has_been_synced(self):
        latest = {'oauthAccount': {'accountUuid': 'new-native-state'}, 'mcpServers': {'native': {'command': '/native'}}}
        changed = False
        original_fsync = os.fsync
        def syncing(fd):
            nonlocal changed
            original_fsync(fd)
            # First fsync is the recovery backup; second is the config temp.
            syncing.count += 1
            if syncing.count == 2 and not changed:
                changed = True
                self.lock.rename(self.base / 'old-lock')
                self.lock.mkdir()
                atomic_json(self.path, latest)
        syncing.count = 0
        with patch('storage.os.fsync', side_effect=syncing):
            with self.assertRaises(RelayError):
                update_mcp_entry(self.store, self.path, 'default', 'relay', {'command': '/relay'})
        self.assertTrue(changed)
        self.assertEqual(read_json(self.path), latest)
        self.assertTrue(self.lock.exists())


if __name__ == '__main__':
    unittest.main()
