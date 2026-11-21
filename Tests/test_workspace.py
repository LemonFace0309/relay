import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from desktop import DesktopStore
from storage import RelayError, atomic_json, read_json


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.default = self.base / "claude"
        self.original = self.base / "desktop"
        self.default.mkdir()
        self.original.mkdir()
        self.identity = str(uuid.uuid4())
        atomic_json(self.original / "config.json", {"lastKnownAccountUuid": self.identity})
        self.store = DesktopStore(self.base / "relay", self.default, self.original)
        with patch("desktop.desktop_processes", return_value=[]), patch("desktop.desktop_version", return_value="6.6395.1"):
            self.store.initialize_desktop()
        for _ in range(4):
            self.store.add_desktop_account()
        self.ids = [a["id"] for a in self.store.state()["accounts"]]
        self.store.mutate(lambda s: [a.update(loggedIn=True, desktopObserved=True,
            desktopAccountUuid=a.get("desktopAccountUuid") or str(uuid.uuid4())) for a in s["accounts"]])
        self.cli = str(uuid.uuid4())
        self.native = "local_" + str(uuid.uuid4())
        primary = self.store.account("default")
        record = Path(primary["desktopProfileDir"]) / "claude-code-sessions" / primary["desktopAccountUuid"] / str(uuid.uuid4()) / (self.native + ".json")
        atomic_json(record, {"sessionId": self.native, "cliSessionId": self.cli, "cwd": str(self.base), "title": "Current work"})
        self.store.mutate(lambda s: s["accounts"][0].update(selectedSessionId=self.native))

    def tearDown(self):
        self.temp.cleanup()

    def target(self):
        method = getattr(self.store, "workspace_target", None)
        self.assertTrue(callable(method), "Desktop needs a current-workspace resolver")
        return method()

    def audit(self):
        method = getattr(self.store, "audit_continuity", None)
        self.assertTrue(callable(method), "Existing profiles need a non-destructive continuity audit")
        return method()

    def test_five_profiles_share_project_and_agent_memory_in_both_directions(self):
        roots = [Path(a["configDir"]) for a in self.store.state()["accounts"]]
        for name in ("projects/repository/memory", "agent-memory/reviewer", "agent-memory-local/reviewer"):
            first = roots[0] / name / "MEMORY.md"
            first.parent.mkdir(parents=True, exist_ok=True)
            first.write_text("A learned project preference\n")
            for root in roots[1:]:
                other = root / name / "MEMORY.md"
                self.assertTrue(other.exists(), name + " must be shared with every account")
                self.assertTrue(os.path.samefile(first, other))
            (roots[-1] / name / "MEMORY.md").write_text("An updated preference\n")
            self.assertEqual(first.read_text(), "An updated preference\n")

    def test_agent_memory_conflict_is_preserved_during_new_profile_setup(self):
        path = self.store.profiles / "conflict" / "agent-memory"
        path.mkdir(parents=True)
        (path / "MEMORY.md").write_text("Keep this independent memory")
        with self.assertRaises(RelayError):
            self.store.prepare_profile("conflict")
        self.assertEqual((path / "MEMORY.md").read_text(), "Keep this independent memory")

    def test_existing_profile_missing_memory_link_is_repaired(self):
        root = Path(self.store.account(self.ids[1])["configDir"])
        link = root / "agent-memory"
        if link.is_symlink():
            link.unlink()
        self.audit()
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), (self.default / "agent-memory").resolve())
        self.assertEqual(self.store.account(self.ids[1]).get("continuityIssues"), [])

    def test_existing_independent_memory_is_reported_without_overwriting(self):
        root = Path(self.store.account(self.ids[1])["configDir"])
        path = root / "agent-memory"
        if path.is_symlink():
            path.unlink()
        path.mkdir(exist_ok=True)
        memory = path / "MEMORY.md"
        memory.write_text("Keep the original")
        self.audit()
        self.assertEqual(memory.read_text(), "Keep the original")
        self.assertIn("agent-memory", self.store.account(self.ids[1]).get("continuityIssues", []))

    def test_auth_runtime_and_schedules_remain_separate_across_five_accounts(self):
        for a in self.store.state()["accounts"][1:]:
            root = Path(a["configDir"])
            for name in ("sessions", "jobs", "scheduled-tasks", "state", "debug", "cache"):
                self.assertFalse((root / name).is_symlink(), name)
            self.assertNotIn("oauthAccount", read_json(root / ".claude.json", {}))

    def test_only_actual_foreground_observation_records_current_workspace(self):
        observation = {"id": "default", "sessionId": self.native, "signedIn": True, "hasDraft": True}
        self.store.observe({"accessibilityEnabled": True, "profiles": [observation], "activeAccountId": "default"})
        workspace = self.store.state().get("workspace", {})
        self.assertEqual(workspace.get("accountId"), "default")
        self.assertEqual(workspace.get("cliSessionId"), self.cli)
        self.store.observe({"accessibilityEnabled": True, "profiles": [{"id": self.ids[1], "signedIn": True}]})
        self.assertEqual(self.store.state()["workspace"], workspace)

    def test_stale_foreground_session_routes_to_its_committed_owner(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default", "cliSessionId": self.cli}))
        owner = self.store.account(self.ids[1])
        atomic_json(self.store.root / "conversation-guards" / (self.cli + ".json"),
            {"phase": "complete", "sessionId": self.cli, "permittedConfig": owner["configDir"]})
        self.assertEqual(self.target()["id"], owner["id"])

    def test_focus_keeps_current_exhausted_account_and_its_draft(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default"}))
        self.store.mutate(lambda s: s["accounts"][0].update(desktopPid=os.getpid(), unsentDraft=True))
        atomic_json(self.store.usage / "default.json", {"five_hour": {"used_percentage": 100, "resets_at": time.time() + 600}})
        self.assertEqual(self.target()["id"], "default")
        self.assertTrue(self.store.account("default")["unsentDraft"])

    def test_new_workspace_can_choose_fifth_account_when_four_are_limited(self):
        for account_id in self.ids[:4]:
            atomic_json(self.store.usage / (account_id + ".json"), {"five_hour": {"used_percentage": 100, "resets_at": time.time() + 600}})
        atomic_json(self.store.usage / (self.ids[-1] + ".json"), {"five_hour": {"used_percentage": 25, "resets_at": time.time() + 600}, "updatedAt": time.time()})
        self.assertEqual(self.target()["id"], self.ids[-1])

    def test_known_available_account_precedes_unknown_preferred_account(self):
        atomic_json(self.store.usage / (self.ids[-1] + ".json"), {"five_hour": {"used_percentage": 25, "resets_at": time.time() + 600}, "updatedAt": time.time()})
        self.assertEqual(self.target()["id"], self.ids[-1])

    def test_removed_last_account_falls_back_without_recreating_it(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "removed-account"}, preferredAccountId=self.ids[-1]))
        self.assertEqual(self.target()["id"], self.ids[-1])
        self.assertEqual(len(self.store.state()["accounts"]), 5)

    def test_conflicting_memory_and_blocked_accounts_are_not_new_destinations(self):
        self.store.mutate(lambda s: [a.update(continuityIssues=["agent-memory"]) for a in s["accounts"][:-1]])
        self.assertEqual(self.target()["id"], self.ids[-1])
        self.store.mutate(lambda s: s["accounts"][-1].update(blockedUntil=time.time() + 600))
        with self.assertRaises(RelayError):
            self.target()

    def test_open_workspace_only_opens_profile_without_moving_or_submitting(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": self.ids[1]}))
        method = getattr(self.store, "open_workspace", None)
        self.assertTrue(callable(method), "Desktop needs an account-aware launch action")
        with patch.object(self.store, "open_profile") as opening, patch.object(self.store, "prepare_handoff") as moving:
            result = method()
        opening.assert_called_once_with(self.ids[1])
        moving.assert_not_called()
        self.assertEqual(result["launchAccountId"], self.ids[1])

    def test_launch_waits_for_preparing_handoff(self):
        atomic_json(self.store.guard_path, {"phase": "preparing", "sessionId": self.cli})
        with self.assertRaises(RelayError):
            self.target()

    def test_running_work_is_a_wait_condition_not_a_failed_destination(self):
        self.store.mutate(lambda s: s["accounts"][0].update(backgroundWork=True))
        with self.assertRaises(RelayError) as caught:
            self.store.selected_record(self.store.account("default"))
        self.assertTrue(getattr(caught.exception, "retryable", False))

    def test_mirrored_history_reaches_all_five_accounts_without_copying_schedules(self):
        for account in self.store.state()["accounts"][1:]:
            root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"] / str(uuid.uuid4())
            root.mkdir(parents=True)
        self.store.synchronize_history()
        for account in self.store.state()["accounts"]:
            root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
            records = [read_json(p) for p in root.glob("*/local_*.json")]
            self.assertEqual([r["cliSessionId"] for r in records], [self.cli])
            self.assertFalse(list(root.glob("*/scheduled-tasks.json")))

    def test_unhanded_mirror_opens_its_verified_busy_writer(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default", "cliSessionId": self.cli}))
        owner = self.store.account(self.ids[1])
        with patch("history.live_writers", create=True, return_value=[
            {"accountId": "default", "config": self.default, "pid": 1, "started": 1, "status": "idle"},
            {"accountId": owner["id"], "config": Path(owner["configDir"]), "pid": 2, "started": 2, "status": "busy"}]):
            self.assertEqual(self.target()["id"], owner["id"])

    def test_missing_committed_owner_is_reported_instead_of_opening_another_account(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default", "cliSessionId": self.cli}))
        atomic_json(self.store.root / "conversation-guards" / (self.cli + ".json"),
            {"phase": "complete", "permittedConfig": str(self.base / "removed")})
        with self.assertRaises(RelayError):
            self.target()

    def test_owner_redirect_returns_exact_session_without_replaying_a_prompt(self):
        owner = self.store.account(self.ids[1])
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default", "cliSessionId": self.cli}))
        atomic_json(self.store.root / "conversation-guards" / (self.cli + ".json"),
            {"phase": "complete", "permittedConfig": owner["configDir"]})
        with patch.object(self.store, "open_profile"), patch.object(self.store, "prepare_handoff") as moving:
            result = self.store.open_workspace()
        self.assertEqual(result.get("launchSessionId"), self.cli)
        self.assertTrue(result.get("launchNeedsReady"))
        moving.assert_not_called()

    def test_owner_redirect_preserves_an_unsent_destination_draft(self):
        owner = self.store.account(self.ids[1])
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default", "cliSessionId": self.cli}))
        self.store.mutate(lambda s: s["accounts"][1].update(unsentDraft=True))
        atomic_json(self.store.root / "conversation-guards" / (self.cli + ".json"),
            {"phase": "complete", "permittedConfig": owner["configDir"]})
        with patch.object(self.store, "open_profile") as opening:
            with self.assertRaises(RelayError):
                self.store.open_workspace()
        opening.assert_not_called()

    def test_removed_account_fallback_does_not_import_its_old_conversation(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "removed", "cliSessionId": self.cli}))
        with patch.object(self.store, "open_profile"), patch.object(self.store, "prepare_handoff") as moving:
            result = self.store.open_workspace()
        self.assertIsNone(result.get("launchSessionId"))
        moving.assert_not_called()

    def test_unreadable_window_does_not_erase_the_saved_workspace(self):
        pointer = {"accountId": "default", "nativeSessionId": self.native, "cliSessionId": self.cli}
        self.store.mutate(lambda s: s.update(workspace=pointer))
        self.store.observe({"accessibilityEnabled": True, "activeAccountId": "default",
                            "profiles": [{"id": "default", "signedIn": None, "sessionId": None}]})
        self.assertEqual(self.store.state().get("workspace"), pointer)

    def test_cold_same_account_with_saved_draft_opens_without_overriding_native_restore(self):
        self.store.mutate(lambda s: s.update(workspace={"accountId": "default", "cliSessionId": self.cli}))
        self.store.mutate(lambda s: s["accounts"][0].update(unsentDraft=True))
        with patch.object(self.store, "open_profile") as opening:
            result = self.store.open_workspace()
        opening.assert_called_once_with("default")
        self.assertIsNone(result.get("launchSessionId"))


if __name__ == "__main__":
    unittest.main()
