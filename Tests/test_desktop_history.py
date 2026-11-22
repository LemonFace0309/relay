import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from desktop import DesktopStore, guard_prompt
from storage import atomic_json, read_json


class DesktopHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.original = self.base / "original"
        self.original.mkdir()
        self.account_uuid = str(uuid.uuid4())
        self.org = str(uuid.uuid4())
        atomic_json(self.original / "config.json", {"lastKnownAccountUuid": self.account_uuid})
        self.store = DesktopStore(self.base / "relay", self.base / "claude", self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="5.11492.5"):
            self.store.initialize_desktop()
        self.target = self.store.add_desktop_account()
        self.target_uuid = str(uuid.uuid4())
        self.target_org = str(uuid.uuid4())
        self.store.mutate(lambda s: [a.update(loggedIn=True, desktopObserved=True,
            desktopAccountUuid=self.target_uuid) for a in s["accounts"] if a["id"] == self.target["id"]])
        self.source_dir = self.original / "claude-code-sessions" / self.account_uuid / self.org
        self.target_dir = Path(self.target["desktopProfileDir"]) / "claude-code-sessions" / self.target_uuid / self.target_org
        self.source_dir.mkdir(parents=True)
        self.target_dir.mkdir(parents=True)
        self.record = {"sessionId": "local_" + str(uuid.uuid4()), "cliSessionId": str(uuid.uuid4()),
            "cwd": str(self.base), "originCwd": str(self.base), "title": "An earlier project",
            "createdAt": 1000, "lastActivityAt": 2000, "isArchived": False, "model": "sonnet",
            "effort": "high", "permissionMode": "plan", "completedTurns": 12}
        self.path = self.source_dir / (self.record["sessionId"] + ".json")
        atomic_json(self.path, self.record)

    def sync(self):
        self.store.observe({"accessibilityEnabled": True, "profiles": []})

    def target_records(self):
        return [read_json(p) for p in self.target_dir.glob("local_*.json")]

    def test_full_history_is_visible_without_switching_each_conversation(self):
        second = dict(self.record, sessionId="local_" + str(uuid.uuid4()), cliSessionId=str(uuid.uuid4()),
            title="Archived worktree", isArchived=True, worktreePath=str(self.base / "branch"))
        atomic_json(self.source_dir / (second["sessionId"] + ".json"), second)
        before = self.path.read_bytes()
        self.sync()
        records = self.target_records()
        self.assertEqual({r["title"] for r in records}, {"An earlier project", "Archived worktree"})
        archived = next(r for r in records if r["title"] == "Archived worktree")
        self.assertTrue(archived["isArchived"])
        self.assertEqual(archived["worktreePath"], str(self.base / "branch"))
        self.assertEqual(next(r for r in records if not r["isArchived"])["effort"], "high")
        self.assertEqual(self.path.read_bytes(), before)

    def test_existing_native_view_with_same_cli_uuid_is_not_duplicated_or_overwritten(self):
        existing = dict(self.record, sessionId="local_" + str(uuid.uuid4()), title="My other account title")
        path = self.target_dir / (existing["sessionId"] + ".json")
        atomic_json(path, existing)
        before = path.read_bytes()
        self.sync()
        self.assertEqual(len(self.target_records()), 1)
        self.assertEqual(path.read_bytes(), before)

    def test_new_mirror_uses_the_native_resume_uri_identity(self):
        self.sync()
        records = self.target_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["sessionId"], "local_" + self.record["cliSessionId"])

    def test_forked_history_points_to_the_destination_parent_view(self):
        child = dict(self.record, sessionId="local_" + str(uuid.uuid4()), cliSessionId=str(uuid.uuid4()),
            title="Fork", forkedFromSessionId=self.record["sessionId"])
        atomic_json(self.source_dir / (child["sessionId"] + ".json"), child)
        self.sync()
        copied = next(r for r in self.target_records() if r["title"] == "Fork")
        self.assertEqual(copied["forkedFromSessionId"], "local_" + self.record["cliSessionId"])

    def test_reload_resumes_the_selected_cli_conversation_instead_of_the_native_view_uuid(self):
        self.store.mutate(lambda s: s["accounts"][0].update(selectedSessionId=self.record["sessionId"]))
        self.sync()
        self.assertEqual(self.store.account("default").get("historyResumeSessionId"), self.record["cliSessionId"])

    def test_stale_mirror_in_an_open_app_offers_a_reload_and_refreshes_once_closed(self):
        self.sync()
        mirror = next(self.target_dir.glob("local_*.json"))
        before = mirror.read_bytes()
        target_id = self.target["id"]
        self.store.mutate(lambda s: [a.update(desktopPid=os.getpid()) for a in s["accounts"] if a["id"] == target_id])
        atomic_json(self.path, dict(self.record, title="Renamed later", lastActivityAt=3000))
        self.sync()
        self.assertEqual(mirror.read_bytes(), before)
        self.assertTrue(self.store.account(target_id).get("historyPendingReload"))
        self.store.mutate(lambda s: [a.update(desktopPid=None) for a in s["accounts"] if a["id"] == target_id])
        self.sync()
        self.assertEqual(read_json(mirror)["title"], "Renamed later")

    def test_history_keeps_syncing_after_a_desktop_patch_release(self):
        self.store.mutate(lambda s: [s["desktop"].update(version="6.28899.9")] +
            [a.update(desktopVersion="6.28899.9") for a in s["accounts"]])
        self.sync()
        self.assertEqual([r["title"] for r in self.target_records()], ["An earlier project"])

    def test_activity_only_changes_do_not_offer_a_history_reload(self):
        # The reload quits that Claude app; it must not nag after every turn.
        self.sync()
        target_id = self.target["id"]
        self.store.mutate(lambda s: [a.update(desktopPid=os.getpid()) for a in s["accounts"] if a["id"] == target_id])
        atomic_json(self.path, dict(self.record, lastActivityAt=9000, lastFocusedAt=9000))
        self.sync()
        self.assertFalse(self.store.account(target_id).get("historyPendingReload"))

    def older_login(self, **fields):
        """A conversation left in the folder of an account that once signed in to this app."""
        folder = self.original / "claude-code-sessions" / str(uuid.uuid4()) / str(uuid.uuid4())
        record = dict(self.record, sessionId="local_" + str(uuid.uuid4()), cliSessionId=str(uuid.uuid4()), **fields)
        atomic_json(folder / (record["sessionId"] + ".json"), record)
        return folder, record

    def test_conversations_from_an_older_login_are_shared_with_both_accounts(self):
        folder, old = self.older_login(title="From an older login")
        before = (folder / (old["sessionId"] + ".json")).read_bytes()
        self.sync()
        originals = {r.get("title") for r in (read_json(p) for p in self.source_dir.glob("local_*.json"))}
        self.assertIn("From an older login", originals)
        self.assertIn("From an older login", {r.get("title") for r in self.target_records()})
        self.assertEqual((folder / (old["sessionId"] + ".json")).read_bytes(), before)

    def test_a_shared_older_login_conversation_stays_deleted_where_you_delete_it(self):
        _, old = self.older_login(title="Delete me here")
        self.sync()
        copy = next(p for p in self.target_dir.glob("local_*.json") if read_json(p).get("title") == "Delete me here")
        copy.unlink()
        self.sync()
        self.assertNotIn("Delete me here", {r.get("title") for r in self.target_records()})

    def test_older_login_fork_points_at_the_shared_parent(self):
        folder, parent = self.older_login(title="Parent")
        child = dict(self.record, sessionId="local_" + str(uuid.uuid4()), cliSessionId=str(uuid.uuid4()),
                     title="Child", forkedFromSessionId=parent["sessionId"])
        atomic_json(folder / (child["sessionId"] + ".json"), child)
        self.sync()
        copied = next(r for r in self.target_records() if r.get("title") == "Child")
        self.assertEqual(copied["forkedFromSessionId"], "local_" + parent["cliSessionId"])

    def opened_untitled_copy(self, own_title=None):
        atomic_json(self.path, dict(self.record, title=""))
        self.sync()
        mirror = next(self.target_dir.glob("local_*.json"))
        # Opening it in the other app is enough to change the copy.
        atomic_json(mirror, dict(read_json(mirror), lastFocusedAt=5000, **({"title": own_title} if own_title else {})))
        atomic_json(self.path, dict(self.record, title="Named later"))
        return mirror

    def test_opened_copy_still_gets_a_missing_title_once_its_app_closes(self):
        mirror = self.opened_untitled_copy()
        self.sync()
        self.assertEqual(read_json(mirror)["title"], "Named later")
        self.assertEqual(read_json(mirror)["lastFocusedAt"], 5000)

    def test_opened_copy_with_a_missing_title_offers_a_reload_while_its_app_is_open(self):
        mirror = self.opened_untitled_copy()
        target_id = self.target["id"]
        self.store.mutate(lambda s: [a.update(desktopPid=os.getpid()) for a in s["accounts"] if a["id"] == target_id])
        self.sync()
        self.assertEqual(read_json(mirror)["title"], "")
        self.assertTrue(self.store.account(target_id).get("historyPendingReload"))

    def test_title_given_in_the_other_account_is_never_replaced(self):
        mirror = self.opened_untitled_copy(own_title="My own name")
        self.sync()
        self.assertEqual(read_json(mirror)["title"], "My own name")

    def test_new_sessions_are_synced_in_both_directions(self):
        self.sync()
        new = dict(self.record, sessionId="local_" + str(uuid.uuid4()), cliSessionId=str(uuid.uuid4()), title="Created in second")
        atomic_json(self.target_dir / (new["sessionId"] + ".json"), new)
        self.sync()
        originals = [read_json(p) for p in self.source_dir.glob("local_*.json")]
        self.assertEqual({r["title"] for r in originals}, {"An earlier project", "Created in second"})

    def test_sync_does_not_copy_resume_jobs_credentials_or_scheduled_tasks(self):
        atomic_json(self.path, dict(self.record, interruptedByQuitAt=1234,
            pendingFirstStart={"task": "must not execute"}, queuedSideSessionNotes=["pending"],
            remoteControlLiveAtUpdateQuit=True, bridgeSessionIds=["private-remote-id"],
            spawnSeed={"env": {"SECRET": "private"}}, remoteMcpServersConfig=[{"token": "private"}]))
        atomic_json(self.source_dir / "scheduled-tasks.json", {"scheduledTasks": [{"id": "a"}]})
        self.sync()
        records = self.target_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["completedTurns"], 12)
        self.assertNotIn("interruptedByQuitAt", records[0])
        self.assertNotIn("pendingFirstStart", records[0])
        self.assertNotIn("bridgeSessionIds", records[0])
        self.assertNotIn("spawnSeed", records[0])
        self.assertNotIn("remoteMcpServersConfig", records[0])
        self.assertFalse((self.target_dir / "scheduled-tasks.json").exists())

    def test_scheduled_run_provenance_is_preserved_without_copying_the_schedule(self):
        atomic_json(self.path, dict(self.record, scheduledTaskId="content-calendar-check"))
        atomic_json(self.source_dir / "scheduled-tasks.json", {"scheduledTasks": [{"id": "content-calendar-check", "enabled": True}]})
        self.sync()
        self.assertEqual(self.target_records()[0].get("scheduledTaskId"), "content-calendar-check")
        self.assertFalse((self.target_dir / "scheduled-tasks.json").exists())

    def test_legacy_cache_cannot_drop_new_history_metadata(self):
        atomic_json(self.path, dict(self.record, scheduledTaskId="content-calendar-check"))
        stat = self.path.stat()
        atomic_json(self.store.root / "history-read-cache.json", {str(self.path): {
            "stamp": [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns],
            "record": self.record}})
        self.sync()
        self.assertEqual(self.target_records()[0].get("scheduledTaskId"), "content-calendar-check")

    def test_deleted_mirrored_history_does_not_reappear(self):
        self.sync()
        records = list(self.target_dir.glob("local_*.json"))
        self.assertEqual(len(records), 1)
        records[0].unlink()
        self.sync()
        self.assertEqual(self.target_records(), [])
        self.assertTrue(self.path.exists())

    def test_changed_source_metadata_updates_an_untouched_mirror(self):
        self.sync()
        atomic_json(self.path, dict(self.record, title="Renamed project", isArchived=True))
        self.sync()
        records = self.target_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Renamed project")
        self.assertTrue(records[0]["isArchived"])

    def test_sync_keeps_edits_made_in_the_destination(self):
        self.sync()
        path = next(self.target_dir.glob("local_*.json"), None)
        self.assertIsNotNone(path)
        atomic_json(path, dict(read_json(path), title="Edited here"))
        atomic_json(self.path, dict(self.record, title="Edited there"))
        self.sync()
        self.assertEqual(read_json(path)["title"], "Edited here")

    def test_unchanged_catalog_does_not_reread_native_history_files(self):
        self.sync()
        self.sync()
        def read_metadata(path, default=None):
            self.assertNotIn("claude-code-sessions", Path(path).parts)
            return read_json(path, default)
        with patch("history.read_json", side_effect=read_metadata):
            self.sync()
        self.assertEqual(len(self.target_records()), 1)

    def test_cached_history_detects_an_in_place_same_size_edit_with_restored_mtime(self):
        self.sync()
        before = self.path.stat()
        raw = self.path.read_text()
        self.path.write_text(raw.replace("An earlier project", "An altered project"))
        os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.sync()
        self.assertEqual(self.target_records()[0]["title"], "An altered project")

    def test_malformed_and_linked_records_do_not_hide_other_history(self):
        (self.source_dir / ("local_" + str(uuid.uuid4()) + ".json")).write_text("broken")
        link = self.source_dir / ("local_" + str(uuid.uuid4()) + ".json")
        link.symlink_to(self.path)
        self.sync()
        self.assertEqual(len(self.target_records()), 1)

    def test_history_guard_stops_a_second_profile_writing_an_open_conversation(self):
        self.sync()
        atomic_json(self.store.default / "sessions/live.json", {"sessionId": self.record["cliSessionId"],
            "pid": os.getpid(), "entrypoint": "claude-desktop", "status": "idle"})
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))

    def test_history_guard_allows_the_owner_and_a_closed_source(self):
        self.sync()
        atomic_json(self.store.default / "sessions/live.json", {"sessionId": self.record["cliSessionId"],
            "pid": os.getpid(), "entrypoint": "claude-desktop", "status": "idle"})
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.store.default)}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))
        (self.store.default / "sessions/live.json").unlink()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))

    def real_writer_pair(self):
        time.sleep(1.05)
        child = subprocess.Popen(["/usr/bin/python3", "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (child.terminate(), child.wait(timeout=5)))
        paths = []
        for root, pid in [(self.store.default, os.getpid()), (Path(self.target["configDir"]), child.pid)]:
            start = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "lstart="],
                env=dict(os.environ, TZ="UTC", LC_ALL="C"), text=True).strip()
            path = root / "sessions/writer.json"
            atomic_json(path, {"sessionId": self.record["cliSessionId"], "pid": pid,
                "procStart": start, "entrypoint": "claude-desktop", "status": "idle"})
            paths.append(path)
        return paths

    def test_idle_copies_choose_one_owner_instead_of_blocking_each_other(self):
        self.sync()
        self.real_writer_pair()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.store.default)}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.target["configDir"]}):
            self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))

    def test_active_foreign_writer_blocks_even_an_older_idle_copy(self):
        self.sync()
        _, foreign = self.real_writer_pair()
        atomic_json(foreign, dict(read_json(foreign), status="working"))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.store.default)}):
            self.assertIsNotNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))

    def test_reused_pid_is_not_a_foreign_conversation_writer(self):
        self.sync()
        _, foreign = self.real_writer_pair()
        atomic_json(foreign, dict(read_json(foreign), procStart="Thu Jan 1 00:00:00 2000"))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.store.default)}):
            self.assertIsNone(guard_prompt(self.store, {"session_id": self.record["cliSessionId"]}))
