from pathlib import Path
import shutil
import sqlite3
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

    def test_a_session_shows_its_title_without_a_files_mention(self):
        row = {"id": "s1", "cwd": "/Users/c/gleam", "state": "idle"}
        shown = lambda title: hostdb.session_object(dict(row, title=title))["title"]  # noqa: E731
        self.assertEqual(shown('@"/Users/c/My Files/up.docx" Plan it'), "Plan it")
        self.assertEqual(shown('@"/Users/studiomini/Library/Application Support/Claude Rela\u2026'), None)
        self.assertEqual((shown("Fix it"), shown(""), shown(None)), ("Fix it", None, None))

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

    def test_a_notice_is_a_host_wide_event_a_warning_unless_it_says_otherwise(self):
        warned = self.db.notice("Relay couldn't finish moving to Plan B.")
        waits = self.db.notice("Claude Code stopped mid-turn in gleam.", chat="7f3c9a1e")
        said = self.db.notice("Moved to Plan B", "info")
        self.assertEqual([(e["seq"], e["session"], e["type"], e["data"]) for e in self.db.events_after(0)], [
            (warned, None, "notice", {"level": "warn", "text": "Relay couldn't finish moving to Plan B."}),
            (waits, None, "notice", {"level": "warn", "text": "Claude Code stopped mid-turn in gleam.",
                                     "chat": "7f3c9a1e"}),
            (said, None, "notice", {"level": "info", "text": "Moved to Plan B"})])
        self.assertEqual([e["seq"] for e in self.db.warnings_since(0)], [warned, waits])

    def test_an_older_database_gains_the_new_columns(self):
        path = self.tmp / "old" / "host.db"
        path.parent.mkdir()
        conn = sqlite3.connect(str(path))
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, plan TEXT, cwd TEXT, title TEXT, state TEXT, "
                     "created REAL, updated REAL, transcript TEXT, model TEXT, permission_mode TEXT, pid INTEGER, "
                     "pid_start TEXT, archived INTEGER NOT NULL DEFAULT 0)")
        conn.execute("INSERT INTO sessions(id, state, created, updated) VALUES ('s1', 'idle', 1.0, 5.0)")
        conn.commit()
        conn.close()
        row = hostdb.HostDB(path).get("sessions", "s1")
        self.assertEqual({k: row[k] for k in ("remote", "effort", "revived", "last_start")},
                         {"remote": "window", "effort": None, "revived": None, "last_start": None})
        self.assertEqual(row["last_activity"], 5.0)  # its last change is the best guess at its last prompt or reply

    def test_the_sessions_an_earlier_relay_ran_itself_open_as_chat_windows(self):   # C1 (hunt 2B)
        # The chat window's sessions, and the conversations an earlier Relay listed from the Claude home, have no kind
        # of their own: each time the store opens they become chat windows, the one kind of session Relay runs now.
        # A host rolled back can add one, so it isn't only when the column is added.
        for sid, remote in (("own", None), ("listed", None), ("served", "server"), ("windowed", "window")):
            self.db.upsert("sessions", {"id": sid, "state": "parked", "created": 1.0, "updated": 1.0, "remote": remote})
        self.db.close()
        reopened = hostdb.HostDB(self.tmp / "host" / "host.db")
        self.assertEqual({row["id"]: row["remote"] for row in reopened.rows("sessions")},
                         {"own": "window", "listed": "window", "served": "server", "windowed": "window"})

    def test_a_folder_an_older_host_added_gets_the_window_its_server_runs_in(self):
        # Rolled back, an older host adds a folder with no window of its own, and runs its server in rc-<name>.
        # Rolled forward, the store fills it in each time it opens, not only when the column is added.
        self.db.conn().execute("INSERT INTO folders(name, path, spawn, added) VALUES ('relay', '/r', 'same-dir', 1.0)")
        self.db.close()
        reopened = hostdb.HostDB(self.tmp / "host" / "host.db")
        (window,) = reopened.conn().execute("SELECT window FROM folders WHERE name = 'relay'").fetchone()
        self.assertEqual(window, "rc-relay")

    def test_a_session_belongs_to_its_folder_or_the_project_its_worktree_came_from(self):
        self.assertEqual(hostdb.folder_name("/Users/someone/Developer/gleam"), "gleam")
        self.assertEqual(hostdb.folder_name("/Users/someone/Developer/gleam/"), "gleam")
        self.assertEqual(hostdb.folder_name("/Users/someone/Developer/gleam/.claude/worktrees/fix-login"), "gleam")
        self.assertEqual(hostdb.folder_name("/Users/someone/Developer/gleam/.claude/worktrees/fix-login/app"), "gleam")
        for cwd in (None, "", "/"):
            with self.subTest(cwd=cwd):
                self.assertIsNone(hostdb.folder_name(cwd))

    def test_the_settings_under_a_prefix_are_read_at_once(self):
        self.db.set_setting("spool:a.jsonl", 120)
        self.db.set_setting("spool:b_c.jsonl", 0)
        self.db.set_setting("SPOOL:upper.jsonl", 1)
        self.db.set_setting("spoolx", 2)
        self.db.set_setting("server_down:relay", 3.5)
        self.assertEqual(self.db.settings("spool:"), {"spool:a.jsonl": 120, "spool:b_c.jsonl": 0})
        self.assertEqual(self.db.settings("spool_"), {})  # its _ is a character, not LIKE's any one
        self.assertEqual(self.db.settings("nothing:"), {})

    def test_the_live_chats_and_an_open_journal_are_found_by_index(self):   # /simplify D1, D2
        plan = lambda sql: " ".join(row[3] for row in self.db.conn().execute("EXPLAIN QUERY PLAN " + sql))
        self.assertIn("transfers_open", plan("SELECT * FROM transfers WHERE finished IS NULL ORDER BY started"))
        self.assertIn("sessions_live", plan(f"SELECT * FROM sessions WHERE archived = 0 AND {hostdb.LIVE_SQL}"))
        # A query of archived alone reads the table in its own order, as before there was an index.
        self.assertNotIn("sessions_live", plan("SELECT * FROM sessions WHERE archived = 0 AND remote = 'server'"))

    def test_settings_round_trip(self):
        self.assertTrue(self.db.setting("example", True))
        self.db.set_setting("example", False)
        self.assertIs(self.db.setting("example", True), False)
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
        for path in (cfg.spool, cfg.logs, cfg.db_path, cfg.rc_settings):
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
