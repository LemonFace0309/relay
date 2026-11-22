import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Engine"))
from engine_work import describe_work, running_work

SESSION = "ce0960f1-28ea-4ad8-8771-d3116a573a09"
# The shape Claude Code 2.1.330 uses for every Bash tool call, foreground or background.
BASH = "/bin/zsh -c source /u/.claude/shell-snapshots/snapshot-zsh-1.sh 2>/dev/null || true && eval 'sleep 60'"
IDLE = {"commands": 0, "openTasks": 0, "recentTasks": 0}


class RunningWorkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.tasks = self.root / "-Users-x-project" / SESSION / "tasks"

    def tearDown(self):
        self.temp.cleanup()

    def work(self, table, now=None):
        return running_work(100, SESSION, now=now, process_table=table, task_root=self.root)

    def test_bash_tool_shell_counts(self):
        table = [(100, 1, "claude"), (200, 100, BASH), (201, 200, "sleep 60")]
        self.assertEqual(self.work(table)["commands"], 1)

    def test_mcp_servers_and_shell_wrappers_do_not_count(self):
        table = [(100, 1, "claude"), (300, 100, "node mcp.js"),
                 (301, 100, "/bin/sh -c npx foo-mcp"), (302, 301, "node foo-mcp")]
        self.assertEqual(self.work(table), IDLE)

    def test_another_engines_commands_do_not_count(self):
        table = [(100, 1, "claude"), (500, 1, "claude"), (600, 500, BASH)]
        self.assertEqual(self.work(table)["commands"], 0)

    def test_open_task_file_counts(self):
        self.tasks.mkdir(parents=True)
        path = self.tasks / "bxyz.output"
        path.write_text("")
        old = time.time() - 600
        os.utime(path, (old, old))
        holder = subprocess.Popen([sys.executable, "-c",
            "import sys, time; f = open(sys.argv[1], 'a'); print('ready', flush=True); time.sleep(30)", str(path)],
            stdout=subprocess.PIPE, text=True)
        try:
            holder.stdout.readline()
            report = self.work([(100, 1, "claude")])
        finally:
            holder.kill()
            holder.wait()
        self.assertEqual(report["openTasks"], 1)
        self.assertEqual(report["recentTasks"], 0)

    def test_recent_task_file_counts_and_old_ones_do_not(self):
        self.tasks.mkdir(parents=True)
        now = time.time()
        for name, mtime in (("new.output", now), ("old.output", now - 600)):
            (self.tasks / name).write_text("x")
            os.utime(self.tasks / name, (mtime, mtime))
        self.assertEqual(self.work([(100, 1, "claude")], now=now)["recentTasks"], 1)

    def test_missing_task_folder_is_not_work(self):
        self.assertEqual(self.work([(100, 1, "claude")]), IDLE)

    def test_describe_work(self):
        self.assertIsNone(describe_work(IDLE))
        self.assertEqual(describe_work({"commands": 2, "openTasks": 2, "recentTasks": 1}),
                         "2 commands running in the background")
        self.assertEqual(describe_work({"commands": 1, "openTasks": 1, "recentTasks": 0}),
                         "a command running in the background")
        self.assertEqual(describe_work({"commands": 0, "openTasks": 1, "recentTasks": 0}),
                         "a background task running")
        self.assertEqual(describe_work({"commands": 0, "openTasks": 0, "recentTasks": 3}),
                         "background activity in the last 2 minutes")


if __name__ == "__main__":
    unittest.main()
