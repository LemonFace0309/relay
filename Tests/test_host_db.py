from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host import config, db as hostdb  # noqa: E402


class HostDBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = hostdb.HostDB(self.tmp / "host" / "host.db")

    def test_events_are_numbered_and_read_back_after_a_seq(self):
        first = self.db.add_event("s1", "session.state", {"state": "idle", "error": None})
        second = self.db.add_event(None, "notice", {"text": "Moved to Plan B", "level": "info"})
        third = self.db.add_event("s1", "message.user", {"text": "Ünïcödé ✓", "promptId": None})
        self.assertLess(first, second)
        self.assertLess(second, third)
        self.assertEqual(self.db.last_seq(), third)
        after = self.db.events_after(first)
        self.assertEqual([e["seq"] for e in after], [second, third])
        self.assertEqual(set(after[0]), {"seq", "t", "session", "type", "data"})
        self.assertIsNone(after[0]["session"])
        self.assertEqual(after[0]["type"], "notice")
        self.assertEqual(after[1]["data"], {"text": "Ünïcödé ✓", "promptId": None})
        self.assertIsInstance(after[1]["t"], float)
        self.assertEqual(self.db.events_after(third), [])
        self.assertEqual([e["seq"] for e in self.db.events_after(0, limit=2)], [first, second])

    def test_settings_round_trip(self):
        self.assertTrue(self.db.setting("auto_transfer", True))
        self.db.set_setting("auto_transfer", False)
        self.assertIs(self.db.setting("auto_transfer", True), False)
        self.db.set_setting("current_plan", "b")
        self.db.set_setting("spool:x.jsonl", 1234)
        self.assertEqual(self.db.setting("current_plan"), "b")
        self.assertEqual(self.db.setting("spool:x.jsonl"), 1234)
        self.assertIsNone(self.db.setting("missing"))

    def test_two_connections_see_each_others_events(self):
        other = hostdb.HostDB(self.tmp / "host" / "host.db")
        mode = self.db.conn().execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode, "wal")
        seq = other.add_event("s1", "notice", {"text": "from the other connection", "level": "info"})
        self.assertEqual(self.db.events_after(0)[-1]["seq"], seq)
        seen = []
        thread = threading.Thread(target=lambda: seen.append(self.db.add_event("s2", "notice", {})))
        thread.start()
        thread.join()
        self.assertEqual(other.last_seq(), seen[0])

    def test_rows_round_trip_with_their_json_columns(self):
        self.db.upsert("plans", {"id": "a", "label": "work", "priority": 0, "usage": {"fiveHour": None}})
        self.db.upsert("plans", {"id": "a", "status": "ok"})
        plan = self.db.get("plans", "a")
        self.assertEqual((plan["label"], plan["status"], plan["usage"]), ("work", "ok", {"fiveHour": None}))
        self.db.upsert("sessions", {"id": "s1", "plan": "a", "state": "idle", "created": 1.0})
        self.db.upsert("sessions", {"id": "s2", "plan": "a", "state": "running", "created": 2.0})
        self.assertEqual([s["id"] for s in self.db.rows("sessions", "state = ?", ("running",))], ["s2"])
        self.assertIsNone(self.db.get("sessions", "nope"))

    def test_config_uses_relay_host_root(self):
        root = self.tmp / "dev"
        cfg = config.load({"RELAY_HOST_ROOT": str(root)})
        self.assertEqual(cfg.host, root / "host")
        self.assertEqual(cfg.store_root, root / "relay")
        self.assertEqual(cfg.shared_home, root / "home")
        for path in (cfg.spool, cfg.requests, cfg.control, cfg.db_path, cfg.overlay):
            self.assertEqual(path.parent, cfg.host)
        self.assertEqual(cfg.api_port, 7788)
        self.assertTrue(cfg.socket.startswith("relay-"))  # never the mini's own server
        self.assertFalse(root.exists())  # loading writes nothing
        mini = config.load({})
        support = Path.home() / "Library" / "Application Support" / "Claude Relay"
        self.assertEqual((mini.host, mini.store_root, mini.shared_home, mini.socket),
                         (support / "host", support, Path.home() / ".claude", "relay"))
        moved = config.load({"RELAY_HOST_ROOT": str(root), "RELAY_HOST_PORT": "7790",
                             "RELAY_HOST_SOCKET": "relay-other"})
        self.assertEqual((moved.api_port, moved.socket), (7790, "relay-other"))


if __name__ == "__main__":
    unittest.main()
