import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import processes  # noqa: E402


class ProcessesTests(unittest.TestCase):
    def tool(self, name, script):
        """`name` runs the shell script while the test runs."""
        patch = mock.patch.dict(os.environ, {"PATH": host_fakes.tool(self, name, script) + ":" + os.environ["PATH"]})
        patch.start()
        self.addCleanup(patch.stop)

    def program(self, *args, cwd=None):
        """A program that sleeps a while, with these arguments, in that folder."""
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", *args], cwd=cwd)
        self.addCleanup(lambda: (child.kill(), child.wait()))
        return child

    def test_a_ps_ended_by_a_signal_is_a_listing_that_failed(self):
        self.tool("ps", "kill -9 $$")  # says nothing, as a ps killed on a loaded Mac would
        with self.assertRaises(processes.Unlisted):
            processes.listing()
        with self.assertRaises(processes.Unlisted):
            processes.started(os.getpid())
        with self.assertRaises(processes.Unlisted):
            processes.elapsed(os.getpid())

    def test_a_listing_cut_short_is_a_listing_that_failed(self):
        self.tool("ps", "echo '    1     0 Thu Nov 26 22:57:01 2026     /sbin/launchd'\nexit 1")
        with self.assertRaises(processes.Unlisted):
            processes.listing()

    def test_a_pid_no_process_has_is_no_process(self):
        child = self.program()
        child.kill()
        child.wait()
        self.assertIsNone(processes.started(child.pid))
        self.assertIsNone(processes.elapsed(child.pid))

    def test_a_pid_is_gone_only_when_the_kernel_says_no_process_has_it(self):   # /simplify D5
        child = self.program()
        for pid in (child.pid, 1, os.getpid()):  # one of the test's own, one of root's, and this process
            with self.subTest(pid=pid):
                self.assertFalse(processes.gone(pid))
        for pid in (0, -1):  # not a pid: a process group, or every process
            with self.subTest(pid=pid):
                self.assertFalse(processes.gone(pid))
        child.kill()
        child.wait()
        self.assertTrue(processes.gone(child.pid))

    def test_a_ps_that_says_nothing_never_reads_as_no_such_process(self):
        # ps answers a pid no process has with nothing and exit 1, and a ps that fails can do the same. The kernel
        # tells them apart: only a pid no process has is no process.
        child = self.program()
        self.tool("ps", "exit 1")
        for pid in (child.pid, 1):  # one of the test's own, and one of root's
            with self.subTest(pid=pid):
                with self.assertRaises(processes.Unlisted):
                    processes.started(pid)
                with self.assertRaises(processes.Unlisted):
                    processes.elapsed(pid)
        child.kill()
        child.wait()
        self.assertIsNone(processes.started(child.pid))
        self.assertIsNone(processes.elapsed(child.pid))

    def test_a_programs_arguments_read_as_they_are_in_any_letters(self):
        binary = "/Users/someone/Library/Application Support/café/claude"
        child = self.program(binary)
        (found,) = [p for p in processes.listing() if p.pid == child.pid]
        self.assertTrue(found.args.endswith(binary), found.args)


if __name__ == "__main__":
    unittest.main()
