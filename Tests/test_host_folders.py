from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import HostError  # noqa: E402
from Host.db import HostDB  # noqa: E402
from Host.folders import Folders  # noqa: E402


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

    def test_seed_adds_the_default_folders_that_exist_once(self):
        for name in ("pathlete", "relay"):
            (self.cfg.projects_root / name).mkdir(parents=True)
        self.assertEqual(self.folders.seed(), ["pathlete", "relay"])
        self.folders.remove("relay")
        self.assertEqual(self.folders.seed(), [])

    def test_an_older_database_gains_the_remote_column(self):
        columns = {row[1] for row in self.db.conn().execute("PRAGMA table_info(sessions)")}
        self.assertIn("remote", columns)


if __name__ == "__main__":
    unittest.main()
