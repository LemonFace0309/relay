import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Host.claude_app import AppSession, AppSessions, folder_name  # noqa: E402
from Host.db import session_object  # noqa: E402

HOME = "/Users/charlesliu"
GLEAM = f"{HOME}/Developer/gleam"
WORKTREE = f"{GLEAM}/.claude/worktrees/charisma-claude-clone-c5b40a"
SCRATCH = (f"{HOME}/Library/Application Support/Claude/scratch-workspaces/70a88007-15af-40f0-9469-ddc7eac60b84/"
           "fe29b59b-0af3-47a9-82dc-5b0ba1c43f9d/scratch-2026-10-23-66090f")
A = "a3ccbe39-a456-4218-a219-19084fad6599"
B = "9e16ce8a-1d2c-4b3a-8f4e-5a6b7c8d9e0f"
C = "63eec4b2-7a8b-4c9d-a0e1-f2a3b4c5d6e7"


class FolderTests(unittest.TestCase):
    def test_a_session_belongs_to_the_folder_it_runs_in(self):
        self.assertEqual(folder_name(GLEAM), "gleam")
        self.assertEqual(folder_name(GLEAM + "/"), "gleam")
        self.assertEqual(folder_name(f"{HOME}/.hermes/cache/scratch"), "scratch")

    def test_a_worktree_belongs_to_the_project_it_was_made_from(self):
        self.assertEqual(folder_name(WORKTREE), "gleam")
        self.assertEqual(folder_name(WORKTREE + "/web"), "gleam")
        # The Claude app says where a worktree came from, wherever the worktree lives.
        self.assertEqual(folder_name(f"{HOME}/conductor/workspaces/pathlete/oslo", origin=f"{HOME}/Developer/pathlete"),
                         "pathlete")

    def test_the_apps_scratch_folders_belong_to_no_folder(self):
        self.assertIsNone(folder_name(SCRATCH))
        self.assertIsNone(folder_name(SCRATCH + "/notes"))
        self.assertIsNone(folder_name(""))
        self.assertIsNone(folder_name(None))


class AppSessionsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.app = AppSessions(self.root)

    def write(self, cli, account="0f1e2d3c", org="4b5a6978", **fields):
        folder = self.root / "claude-code-sessions" / account / org
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"local_{cli[::-1]}.json"
        record = {"sessionId": f"local_{cli[::-1]}", "cliSessionId": cli, "cwd": GLEAM, **fields}
        path.write_text(json.dumps(record))
        return path

    def test_each_conversation_has_the_apps_title_task_and_origin(self):
        self.write(A, cwd=WORKTREE, originCwd=GLEAM, worktreeName="charisma-claude-clone-c5b40a",
                   title="Charisma v2 Claude-written clone, hill-climbed", titleSource="tool", isArchived=False)
        self.write(B, account="7a6b5c4d", cwd=f"{HOME}/Developer/humanpost", originCwd=f"{HOME}/Developer/humanpost",
                   title="Gleam × HumanPost daily videos", scheduledTaskId="gleam-humanpost-daily", isArchived=True)
        self.write(C, title="   ")
        records = self.app.read()
        self.assertEqual(records[A], AppSession(title="Charisma v2 Claude-written clone, hill-climbed", archived=False,
                                                task=None, origin=GLEAM))
        # Started where it was opened, so it has no origin of its own.
        self.assertEqual(records[B], AppSession(title="Gleam × HumanPost daily videos", archived=True,
                                                task="gleam-humanpost-daily", origin=None))
        self.assertEqual(records[C], AppSession(title=None, archived=False, task=None, origin=None))

    def test_a_record_is_read_again_once_it_changes(self):
        path = self.write(A, title="Draft one")
        stamp = time.time() - 60
        os.utime(path, (stamp, stamp))
        self.assertEqual(self.app.read()[A].title, "Draft one")
        # Same size and age: the record read before still stands.
        path.write_text(path.read_text().replace("Draft one", "Draft two"))
        os.utime(path, (stamp, stamp))
        self.assertEqual(self.app.read()[A].title, "Draft one")
        os.utime(path, (stamp + 5, stamp + 5))
        self.assertEqual(self.app.read()[A].title, "Draft two")
        path.unlink()
        self.assertNotIn(A, self.app.read())

    def test_records_it_cant_read_are_left_out(self):
        self.assertEqual(AppSessions(self.root / "nowhere").read(), {})
        folder = self.root / "claude-code-sessions" / "0f1e2d3c" / "4b5a6978"
        folder.mkdir(parents=True)
        (folder / "local_broken.json").write_text('{"cliSessionId": "')
        (folder / "local_list.json").write_text("[]")
        self.write("", title="No session")
        self.write(A, title="Readable")
        self.assertEqual(list(self.app.read()), [A])


class SessionObjectTests(unittest.TestCase):
    def test_a_session_says_its_folder_its_task_and_whether_its_archived(self):
        found = session_object({"id": A, "cwd": WORKTREE, "origin": None, "task": "nightly-reposts", "archived": 1})
        self.assertEqual((found["project"], found["scheduledTask"], found["archived"]), ("gleam", "nightly-reposts", True))
        found = session_object({"id": B, "cwd": SCRATCH})
        self.assertEqual((found["cwd"], found["project"], found["scheduledTask"], found["archived"]),
                         (SCRATCH, None, None, False))
        found = session_object({"id": C, "cwd": f"{HOME}/conductor/workspaces/pathlete/oslo",
                                "origin": f"{HOME}/Developer/pathlete"})
        self.assertEqual(found["project"], "pathlete")


if __name__ == "__main__":
    unittest.main()
