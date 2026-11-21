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
sys.path.insert(0, str(ROOT / "Engine"))
from Contracts import events, tmux_session

FAKE_TUI_SOURCE = r'''
import os, sys, termios, tty
out = sys.argv[1]
fd = sys.stdin.fileno()
tty.setraw(fd)
os.write(1, b"\x1b[?2004h")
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

    def write_events(self, rows):
        self.file.write_text("".join(
            json.dumps({"t": t, "kind": "hook", "event": ev, "data": data}) + "\n"
            for t, ev, data in rows))

    def test_paste_delivers_multiline_text_intact(self):
        self.tmux.start("w", ["/usr/bin/python3", str(self.fake_tui), str(self.out)], self.tmp)
        time.sleep(0.5)
        self.tmux.paste("w", "line one\nline two")
        data = self.wait_file(self.out)
        self.assertTrue(data.startswith("\x1b[200~") and data.endswith("\x1b[201~"))
        self.assertEqual(data[6:-6].replace("\r", "\n"), "line one\nline two")

    def test_capture_returns_screen_text(self):
        self.tmux.start("w", ["sh", "-c", "printf 'hello-capture\\n'; sleep 5"], self.tmp)
        time.sleep(0.5)
        self.assertIn("hello-capture", self.tmux.capture("w"))

    def test_stop_kills_process_group_and_confirms_exit(self):
        self.tmux.start("w", ["sh", "-c", f"sleep 300 & echo $! > {self.pidfile}; wait"], self.tmp)
        child = int(self.wait_file(self.pidfile))
        self.assertTrue(self.tmux.stop("w"))
        self.assertTrue(self.tmux.pane_dead("w"))
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_respawn_reuses_window(self):
        first = self.tmux.start("w", ["sleep", "300"], self.tmp)
        self.tmux.stop("w")
        second = self.tmux.respawn("w", ["sh", "-c", "printf 'second\\n'; sleep 5"], self.tmp)
        time.sleep(0.5)
        self.assertNotEqual(first, second)
        self.assertIn("second", self.tmux.capture("w"))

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
