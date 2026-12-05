"""Relay's own tmux server (`tmux -L <socket>`): one session, `relay`, with a window per Claude session named after
its ID, a `login-<plan>` window per sign-in, a `usage-<plan>` window per plan, and a window per served folder's server
(Host.folders.window_name).

Windows are found by exact name and aimed at by window ID. tmux would otherwise take `login-a` to mean `login-ab`,
and `display-message` quietly answers for another window when the one named doesn't exist. A program starts only in
the folder it's given (start).
"""
from __future__ import annotations

from pathlib import Path
import shlex
from typing import Optional

from Contracts.tmux_session import Tmux, TmuxError
from Host import HostError
from Host.config import HostConfig

NO_WINDOW = "@4294967295"  # an ID tmux never hands out, so a command aimed at it fails with "can't find window"
# Why a command over SSH doesn't start Relay's tmux server: one started there would run every program Relay starts
# in the SSH session, where macOS keeps the login keychain from Claude Code, and Relay Host would keep it.
NOT_RUNNING = ("Relay Host isn't running on the mini yet. Log in on the mini first, and Relay Host starts with your "
               "session: over SSH, Relay doesn't start it for you, as Claude Code couldn't read your sign-ins there.")
WIDTH, HEIGHT = 200, 50     # wide enough that a sign-in link rarely wraps; an attached terminal resizes it


class HostTmux(Tmux):
    def __init__(self, cfg: HostConfig, starts_server: bool = True):
        super().__init__(socket=cfg.socket, binary=cfg.tmux_bin, session=cfg.tmux_session)
        # Whether this process may start Relay's tmux server: Relay Host, and a command, in the mini's own login
        # session, may; nothing over SSH may (NOT_RUNNING).
        self.starts_server = starts_server

    def ensure_server(self) -> None:
        """Relay's session in Relay's tmux server, which a process that may (starts_server) starts when none runs."""
        if self._run("has-session", "-t", "=" + self.session, check=False).returncode != 0:
            if not self.starts_server and self._run("list-sessions", check=False).returncode != 0:
                raise HostError(NOT_RUNNING, 503)
            self._run("new-session", "-d", "-s", self.session, "-x", str(WIDTH), "-y", str(HEIGHT), "-n", "relay")
        for option, value in (("remain-on-exit", "on"), ("history-limit", "20000"), ("allow-rename", "off")):
            self._run("set-option", "-g", option, value)

    def windows(self) -> dict:
        """Window name -> window ID, for this server's relay session. Empty when no server runs."""
        result = self._run("list-windows", "-t", "=" + self.session, "-F", "#{window_id}\t#{window_name}",
                           check=False)
        found = {}
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                window_id, _, name = line.partition("\t")
                found.setdefault(name, window_id)
        return found

    def window(self, name: str) -> Optional[str]:
        return self.windows().get(name)

    def server_pid(self) -> Optional[int]:
        """The pid of Relay's tmux server, or None when none runs or its answer can't be read."""
        pid = self._run("display-message", "-p", "#{pid}", check=False).stdout.strip()
        return int(pid) if pid.isdigit() else None

    def _target(self, name: str) -> str:
        return self.window(name) or NO_WINDOW

    def alive(self, name: str) -> bool:
        """Whether the window exists and its program is still running."""
        return self.window(name) is not None and not self.pane_dead(name)

    def open(self, name: str, argv: list, cwd: Path) -> Optional[int]:
        """Run argv in a new window `name`, in place of one whose program has ended: a pane started again keeps lines
        of its last program, which would read as this one's. A window whose program still runs is refused, so one
        window never holds two programs. A tmux server that has gone away, crashed or killed, is started again."""
        self.ensure_server()
        if self.window(name) is not None:
            if not self.pane_dead(name):
                raise TmuxError(f"window {name} still has a running program")
            self.kill_window(name)
        return self.start(name, argv, cwd)

    def start(self, name: str, argv: list, cwd: Path) -> Optional[int]:
        """Run argv in a new window `name`, in the folder `cwd` and nowhere else. tmux reads formats in a window's name
        and start folder (`#S` is the session's name; `##` is a #), so each # is doubled there. It starts a program in
        the home folder when its start folder isn't there, so /bin/sh changes into the folder first, and when it
        can't, nothing runs. A command in words of its own is run as it is, never read for formats or by the user's
        own shell."""
        self._run("new-window", "-d", "-t", f"{self.session}:", "-n", name.replace("#", "##"),
                  "-c", str(cwd).replace("#", "##"), "/bin/sh", "-c", 'cd -- "$0" && exec "$@"', str(cwd), *argv)
        return self.pane_pid(name)

    def respawn(self, name: str, argv: list, cwd: Path) -> Optional[int]:
        """Never in Relay's windows: Tmux's respawn runs argv through the user's shell, with neither the folder check
        nor the doubled #s that start gives, and over a pane whose last program's lines would read as this one's.
        open starts a window afresh instead."""
        raise NotImplementedError("Relay starts a window's program with open, never respawn")

    def started_with(self, name: str) -> Optional[list]:
        """The words the window's program was started with, as tmux keeps them for as long as the window lasts,
        whichever process started it. None when there's no such window, or tmux's answer can't be read."""
        window_id = self.window(name)
        if window_id is None:
            return None
        result = self._run("display-message", "-p", "-t", window_id, "#{pane_start_command}", check=False)
        if result.returncode != 0:
            return None
        try:
            return shlex.split(result.stdout.strip())
        except ValueError:
            return None

    def capture(self, name: str, lines: int = 200, join: bool = False, colours: bool = False) -> str:
        """The window's screen and the last `lines` lines above it; with lines=0, the screen as it is now. With
        `colours`, the codes the screen is drawn with are kept (Host.screen.typed_in_box)."""
        args = ["capture-pane", "-p", "-t", self._target(name)]
        if lines:
            args += ["-S", f"-{lines}"]
        if join:
            args.insert(2, "-J")  # rejoin lines the terminal wrapped, so a long link reads whole
        if colours:
            args.insert(2, "-e")
        return self._run(*args).stdout

    def send_keys(self, name: str, *keys: str) -> None:
        self._run("send-keys", "-t", self._target(name), *keys)

    def answer_yes(self, name: str) -> None:
        """Answer y to the question in the window: "Enable Remote Control? (y/n)" (Host.screen.ENABLE_ASK)."""
        self.send_keys(name, "y", "Enter")

    def kill_window(self, name: str) -> None:
        window_id = self.window(name)
        if window_id:
            self._run("kill-window", "-t", window_id, check=False)
