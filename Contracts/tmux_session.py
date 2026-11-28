from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import time
from pathlib import Path

SOCKET = "relay-contracts"
BG_SOCKET = "relay-contracts-bg"
SESSION = "contracts"
TMUX_FLOOR = (3, 3)
CALL_TIMEOUT = 15


def tmux_version(binary: str = "tmux") -> tuple[int, int]:
    out = subprocess.run([binary, "-V"], check=True, text=True, capture_output=True,
                         timeout=CALL_TIMEOUT).stdout
    match = re.search(r"(\d+)\.(\d+)", out)
    if not match:
        raise ValueError(f"unrecognised tmux version: {out!r}")
    return int(match.group(1)), int(match.group(2))


def process_start_time(pid: int) -> str | None:
    result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                            text=True, capture_output=True, timeout=CALL_TIMEOUT)
    value = result.stdout.strip()
    return value if result.returncode == 0 and value else None


class TmuxError(RuntimeError):
    """A tmux command failed. The message carries tmux's own words."""


# What tmux says when there is no server to talk to, which kill-server treats as done.
NO_SERVER = ("no server running", "error connecting to")


class Tmux:
    def __init__(self, socket: str = SOCKET, binary: str = "tmux", session: str = SESSION):
        self.socket = socket
        self.binary = binary
        self.session = session

    def _run(self, *args: str, input: str | None = None,
             check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run([self.binary, "-L", self.socket, *args], text=True, capture_output=True,
                                input=input, timeout=CALL_TIMEOUT)
        if check and result.returncode != 0:
            raise TmuxError(f"tmux {args[0] if args else ''} failed (exit {result.returncode}): "
                            f"{result.stderr.strip()[-300:]}")
        return result

    def _target(self, name: str) -> str:
        return f"{self.session}:{name}"

    def ensure_server(self) -> None:
        if self._run("has-session", "-t", self.session, check=False).returncode != 0:
            self._run("new-session", "-d", "-s", self.session)
        self._run("set-option", "-g", "remain-on-exit", "on")
        self._run("set-option", "-g", "history-limit", "20000")

    def start(self, name: str, argv: list[str], cwd: Path) -> int:
        self._run("new-window", "-d", "-t", f"{self.session}:", "-n", name,
                  "-c", str(cwd), shlex.join(argv))
        return self.pane_pid(name)

    def respawn(self, name: str, argv: list[str], cwd: Path) -> int:
        self._run("respawn-pane", "-k", "-t", self._target(name),
                  "-c", str(cwd), shlex.join(argv))
        return self.pane_pid(name)

    def pane_pid(self, name: str) -> int | None:
        result = self._run("display-message", "-p", "-t", self._target(name),
                           "#{pane_pid}", check=False)
        text = result.stdout.strip()
        return int(text) if result.returncode == 0 and text.isdigit() else None

    def pane_dead(self, name: str) -> bool:
        result = self._run("display-message", "-p", "-t", self._target(name),
                           "#{pane_dead}", check=False)
        return result.returncode == 0 and result.stdout.strip() == "1"

    def paste(self, name: str, text: str) -> None:
        self._run("load-buffer", "-b", "relay", "-", input=text)
        self._run("paste-buffer", "-p", "-d", "-b", "relay", "-t", self._target(name))

    def enter(self, name: str) -> None:
        self._run("send-keys", "-t", self._target(name), "Enter")

    def capture(self, name: str, lines: int = 200) -> str:
        return self._run("capture-pane", "-p", "-t", self._target(name),
                         "-S", f"-{lines}").stdout

    def stop(self, name: str, timeout: float = 10.0) -> bool:
        pid = self.pane_pid(name)
        if pid is None or self.pane_dead(name):
            # A dead pane keeps reporting its old PID, which may have been reused.
            return True
        started = process_start_time(pid)

        def leader_gone() -> bool:
            if self._pid_gone(pid):  # the kernel's word, without ps
                return True
            now = process_start_time(pid)
            return now is None or now != started

        def wait(done, limit: float) -> bool:
            deadline = time.monotonic() + limit
            while True:
                if done():
                    return True
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)

        self._signal_group(pid, signal.SIGTERM)
        if not wait(leader_gone, timeout):
            self._signal_group(pid, signal.SIGKILL)
            if not wait(leader_gone, 5.0):
                return False
        # The leader is gone; anything it left in the group (a child that
        # ignored SIGTERM) must not survive.
        self._signal_group(pid, signal.SIGKILL)
        return wait(lambda: self._group_gone(pid), timeout)

    @staticmethod
    def _pid_gone(pid: int) -> bool:
        """Whether no process has the pid. One that has it may be another program by now, which its start tells."""
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        return False

    @staticmethod
    def _group_gone(pgid: int) -> bool:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        return False

    @staticmethod
    def _signal_group(pid: int, sig: int) -> None:
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            pass

    def kill_server(self) -> None:
        """Stop this tmux server. Quiet when none is running; anything else is reported."""
        result = self._run("kill-server", check=False)
        error = result.stderr.strip()
        if result.returncode != 0 and not any(phrase in error.lower() for phrase in NO_SERVER):
            raise TmuxError(f"tmux kill-server failed (exit {result.returncode}): {error[-300:]}")
