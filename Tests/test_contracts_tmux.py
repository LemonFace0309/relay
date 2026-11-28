import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import events, tmux_session

FAKE_TUI_SOURCE = r'''
import os, sys, termios, tty
out = sys.argv[1]
fd = sys.stdin.fileno()
tty.setraw(fd)
os.write(1, b"\x1b[?2004h")
open(out + ".ready", "w").close()
buf = b""
while not buf.endswith(b"\x1b[201~"):
    chunk = os.read(fd, 1024)
    if not chunk:
        break
    buf += chunk
with open(out + ".tmp", "wb") as f:
    f.write(buf)
os.rename(out + ".tmp", out)
'''


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class TmuxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        cls.fake_tui = cls.root / "fake_tui.py"
        cls.fake_tui.write_text(FAKE_TUI_SOURCE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=self.root))
        self.out = self.tmp / "out.bin"
        self.pidfile = self.tmp / "pid"
        self.empty_file = self.tmp / "empty.jsonl"
        self.empty_file.write_text("")
        self.file = self.tmp / "events.jsonl"
        self.tmux = tmux_session.Tmux(socket=f"relay-contracts-test-{os.getpid()}")
        self.tmux.ensure_server()

    def tearDown(self):
        self.tmux.kill_server()

    def wait_file(self, path, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if path.exists() and path.stat().st_size > 0:
                return path.read_bytes().decode() if path == self.out else path.read_text()
            time.sleep(0.05)
        self.fail(f"{path} never appeared")

    def wait_capture(self, name, text, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if text in self.tmux.capture(name):
                return
            time.sleep(0.05)
        self.fail(f"{text!r} never appeared on screen")

    def wait_until(self, condition, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if condition():
                return
            time.sleep(0.05)
        self.fail("condition never became true")

    def assert_process_gone(self, pid, timeout=2.0):
        def gone():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if gone():
                return
            time.sleep(0.05)
        self.fail(f"process {pid} still alive after {timeout}s")

    def write_events(self, rows):
        self.file.write_text("".join(
            json.dumps({"t": t, "kind": "hook", "event": ev, "data": data}) + "\n"
            for t, ev, data in rows))

    def test_paste_delivers_multiline_text_intact(self):
        self.tmux.start("w", ["/usr/bin/python3", str(self.fake_tui), str(self.out)], self.tmp)
        self.wait_until(lambda: Path(str(self.out) + ".ready").exists())
        self.tmux.paste("w", "line one\nline two")
        data = self.wait_file(self.out)
        self.assertTrue(data.startswith("\x1b[200~") and data.endswith("\x1b[201~"))
        self.assertEqual(data[6:-6].replace("\r", "\n"), "line one\nline two")

    def test_capture_returns_screen_text(self):
        self.tmux.start("w", ["sh", "-c", "printf 'hello-capture\\n'; sleep 5"], self.tmp)
        self.wait_capture("w", "hello-capture")

    def test_stop_kills_process_group_and_confirms_exit(self):
        self.tmux.start("w", ["sh", "-c", f"sleep 300 & echo $! > {self.pidfile}; wait"], self.tmp)
        child = int(self.wait_file(self.pidfile))
        self.assertTrue(self.tmux.stop("w"))
        self.assertTrue(self.tmux.pane_dead("w"))
        self.assert_process_gone(child)

    def test_stop_on_dead_pane_does_not_signal(self):
        self.tmux.start("w", ["true"], self.tmp)
        self.wait_until(lambda: self.tmux.pane_dead("w"))
        with mock.patch("os.killpg") as killpg:
            self.assertTrue(self.tmux.stop("w"))
        killpg.assert_not_called()

    def test_stop_escalates_to_sigkill(self):
        self.tmux.start("w", ["sh", "-c", "trap '' TERM; sleep 300"], self.tmp)
        time.sleep(0.3)
        began = time.monotonic()
        self.assertTrue(self.tmux.stop("w", timeout=1.0))
        self.assertGreaterEqual(time.monotonic() - began, 1.0)
        self.assertTrue(self.tmux.pane_dead("w"))

    def test_stop_kills_term_ignoring_child(self):
        self.tmux.start("w", ["sh", "-c",
                              f"(trap '' TERM; sleep 300) & echo $! > {self.pidfile}; wait"],
                        self.tmp)
        child = int(self.wait_file(self.pidfile))
        self.assertTrue(self.tmux.stop("w"))
        self.assert_process_gone(child)

    def test_respawn_reuses_window(self):
        first = self.tmux.start("w", ["sleep", "300"], self.tmp)
        self.tmux.stop("w")
        second = self.tmux.respawn("w", ["sh", "-c", "printf 'second\\n'; sleep 5"], self.tmp)
        self.assertNotEqual(first, second)
        self.wait_capture("w", "second")

    def test_a_named_session_holds_its_windows(self):
        self.assertEqual(self.tmux.session, tmux_session.SESSION)  # the default is unchanged
        named = tmux_session.Tmux(socket=f"relay-contracts-test-{os.getpid()}-named", session="relay")
        self.addCleanup(named.kill_server)
        named.ensure_server()
        named.start("w", ["sh", "-c", "printf 'in-relay\\n'; sleep 5"], self.tmp)
        sessions = named._run("list-sessions", "-F", "#{session_name}").stdout.split()
        self.assertEqual(sessions, ["relay"])
        deadline = time.time() + 5
        while "in-relay" not in named.capture("w") and time.time() < deadline:
            time.sleep(0.05)
        self.assertIn("in-relay", named.capture("w"))

    def test_a_tmux_error_includes_its_stderr(self):
        # Without tmux's own words, a failure reads only "returned non-zero exit status 1".
        lone = tmux_session.Tmux(socket="relay-contracts-test-none")
        with self.assertRaises(tmux_session.TmuxError) as raised:
            lone._run("has-session", "-t", "nope")
        self.assertIn("has-session", str(raised.exception))
        self.assertRegex(str(raised.exception), "(?i)error connecting|no server running")

    def test_kill_server_without_a_server_is_quiet(self):
        tmux_session.Tmux(socket="relay-contracts-test-none").kill_server()

    def test_kill_server_reports_other_failures(self):
        failed = subprocess.CompletedProcess([], 1, "", "permission denied")
        with mock.patch.object(tmux_session.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(tmux_session.TmuxError, "kill-server failed.*permission denied"):
                tmux_session.Tmux(socket="relay-contracts-test-none").kill_server()

    def test_kill_server_is_idempotent(self):
        self.tmux.kill_server()
        self.tmux.kill_server()

    def test_wait_for_times_out_with_event_name(self):
        with self.assertRaisesRegex(TimeoutError, "Stop"):
            events.wait_for(self.empty_file, "Stop", timeout=0.3)

    def test_wait_for_respects_after_and_predicate(self):
        self.write_events([(1, "Stop", {}), (5, "Stop", {"x": 1}), (6, "Stop", {"x": 2})])
        self.assertEqual(events.wait_for(
            self.file, "Stop", after=2, predicate=lambda r: r["data"]["x"] == 2)["t"], 6)


if __name__ == "__main__":
    unittest.main()
