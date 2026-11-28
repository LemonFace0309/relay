from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Tests"))
import host_fakes  # noqa: E402
from Host import processes  # noqa: E402
from Host.tmux import HostTmux  # noqa: E402


@unittest.skipIf(shutil.which("tmux") is None, "tmux not installed")
class HostTmuxTests(unittest.TestCase):
    def setUp(self):
        self.cfg = host_fakes.make_host(self)
        self.tmux = HostTmux(self.cfg)

    def test_the_server_pid_is_relays_own_tmux_servers_while_one_runs(self):
        self.assertIsNone(self.tmux.server_pid())
        self.tmux.ensure_server()
        pid = self.tmux.server_pid()
        self.assertIsNotNone(pid)
        self.assertIn(self.cfg.socket, processes.command(pid))

    def test_a_question_is_answered_yes_with_y_and_enter(self):
        answer = self.cfg.test_tmp / "answer"
        self.tmux.ensure_server()
        self.tmux.start("asked", [sys.executable, "-c", f"open({str(answer)!r}, 'w').write(input())"],
                        self.cfg.test_tmp)
        self.tmux.answer_yes("asked")
        host_fakes.wait_until(answer.exists, message="the question was never answered")
        host_fakes.wait_until(lambda: answer.read_text() == "y", message=f"answered {answer.read_text()!r}")

    def test_a_window_is_never_respawned(self):
        self.tmux.ensure_server()
        self.tmux.start("chat", [sys.executable, "-c", "import time; time.sleep(30)"], self.cfg.test_tmp)
        with self.assertRaises(NotImplementedError):
            self.tmux.respawn("chat", ["/bin/sh", "-c", "echo replaced"], self.cfg.test_tmp)
        self.assertTrue(self.tmux.alive("chat"))  # what ran there runs on


if __name__ == "__main__":
    unittest.main()
