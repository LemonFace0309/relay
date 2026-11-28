import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host.locks import file_lock, take  # noqa: E402


class LockTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = Path(folder) / "updater.lock"

    def test_a_lock_is_one_holders_at_a_time_and_goes_with_its_file(self):
        fd = take(self.path)
        self.assertIsNotNone(fd)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)  # made for Relay alone
        self.assertIsNone(take(self.path, blocking=False))  # another holder, in this process or another
        os.close(fd)
        again = take(self.path, blocking=False)
        self.assertIsNotNone(again)
        os.close(again)

    def test_a_file_lock_says_whether_it_was_taken_and_lets_go_after(self):
        with file_lock(self.path) as held:
            self.assertTrue(held)
            with file_lock(self.path, blocking=False) as also:
                self.assertFalse(also)
        with file_lock(self.path, blocking=False) as held:
            self.assertTrue(held)

    def test_a_file_lock_that_blocks_waits_for_the_holder(self):
        order = []
        taken = threading.Event()

        def hold():
            with file_lock(self.path):
                taken.set()
                time.sleep(0.3)
                order.append("released")
        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(taken.wait(5))
        with file_lock(self.path) as held:
            order.append("taken")
            self.assertTrue(held)
        holder.join()
        self.assertEqual(order, ["released", "taken"])


if __name__ == "__main__":
    unittest.main()
