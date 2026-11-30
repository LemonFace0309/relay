from pathlib import Path
import re
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.folders import Folders, login_window, usage_window, window_name  # noqa: E402


class FoldersTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.db = HostDB(self.cfg.test_tmp / "folders.db")
        self.addCleanup(self.db.close)
        self.folders = Folders(self.db, self.cfg)

    def test_add_and_remove_a_folder(self):
        (self.cfg.projects_root / "pathlete").mkdir(parents=True)
        row = self.folders.add(str(self.cfg.projects_root / "pathlete"))
        self.assertEqual((row["name"], row["spawn"]), ("pathlete", "same-dir"))
        self.assertEqual([r["name"] for r in self.folders.rows()], ["pathlete"])
        self.assertEqual(self.folders.get("pathlete")["path"], str((self.cfg.projects_root / "pathlete").resolve()))
        self.assertIsNone(self.folders.get("nope"))
        self.folders.remove("pathlete")
        self.assertEqual(self.folders.rows(), [])

    def test_add_refuses_what_it_cant_serve(self):
        with self.assertRaises(HostError) as missing:
            self.folders.add("/nope/app")
        self.assertEqual(missing.exception.status, 400)
        self.assertIn("There's no folder at", str(missing.exception))
        for parent in ("a", "b"):
            (self.cfg.test_tmp / parent / "app").mkdir(parents=True)
        self.folders.add(str(self.cfg.test_tmp / "a" / "app"))
        with self.assertRaises(HostError) as taken:
            self.folders.add(str(self.cfg.test_tmp / "b" / "app"))
        self.assertEqual(taken.exception.status, 409)
        self.assertIn("already serves a folder named app", str(taken.exception))
        with self.assertRaises(HostError) as bogus:
            self.folders.add(str(self.cfg.test_tmp / "a" / "app"), spawn="bogus")
        self.assertEqual(bogus.exception.status, 400)

    def test_a_first_run_serves_no_folder_by_itself_and_seeds_once(self):
        # Relay for Mac asks which folders to serve as it sets a Mac up: a new host serves none of its own accord,
        # whatever folders its projects folder holds.
        for name in ("pathlete", "relay"):
            (self.cfg.projects_root / name).mkdir(parents=True)
        self.assertEqual(self.folders.seed(), [])
        self.assertEqual(self.folders.rows(), [])
        self.assertTrue(self.db.setting("folders_seeded"))
        with mock.patch("Host.folders.DEFAULT_FOLDERS", ("relay",)):
            self.assertEqual(self.folders.seed(), [])  # once seeded, never again

    def test_each_folders_server_window_has_a_plain_name_of_its_own(self):
        names = {"C#Sharp": "rc-c-sharp-", "café": "rc-cafe-", "My App": "rc-my-app-", "a+b": "rc-a-b-",
                 "日本": "rc-folder-"}
        for name, start in names.items():
            with self.subTest(name=name):
                (self.cfg.projects_root / name).mkdir(parents=True)
                row = self.folders.add(str(self.cfg.projects_root / name))
                self.assertEqual(row["window"], window_name(name, row["path"]))
                self.assertRegex(row["window"], "^" + re.escape(start) + "[0-9a-f]{6}$")
        # Two folders of one name at two paths never share a window, as one at a path reused would its old server.
        self.assertNotEqual(window_name("app", "/Users/charles/Developer/app"),
                            window_name("app", "/Users/charles/Work/app"))

    def test_each_plans_sign_in_and_usage_windows_are_named_after_it(self):
        self.assertEqual((login_window("a"), usage_window("a")), ("login-a", "usage-a"))
        self.assertEqual((login_window("plan27"), usage_window("plan27")), ("login-plan27", "usage-plan27"))

    def test_an_older_database_gains_the_remote_column(self):
        columns = {row[1] for row in self.db.conn().execute("PRAGMA table_info(sessions)")}
        self.assertIn("remote", columns)


if __name__ == "__main__":
    unittest.main()
