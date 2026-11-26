"""One `claude remote-control` server for each served folder, under the current plan, each in a tmux window named
`rc-<folder>`. The state of each is read off its screen and kept in memory, by the daemon. A move from the command
line stops and starts the windows itself, and the daemon takes them over afterwards."""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from Contracts.tmux_session import TmuxError, process_start_time
from Host import HostError
from Host.config import HostConfig
from Host.db import HostDB
from Host.folders import Folders
from Host.plans import Plans, claude_command
from Host.tmux import HostTmux

RESTART_BACKOFF = (1.0, 5.0, 30.0, 120.0, 300.0)
BLOCKED_RETRY = 300.0
STABLE = 60.0  # a server that has served this long before it exits starts the backoff again
PREFIX = "rc-"  # every window named so is a server

ENABLE_PROMPT = "Enable Remote Control? (y/n)"
SERVED_BY_APP = "already served by the Claude app"
SERVED_BY_TERMINAL = "already served by a terminal"
URL = re.compile(r"https://claude\.ai/code\?environment=\S+")
DEAD = re.compile(r"Pane is dead \(status (\d+)")


class Servers:
    def __init__(self, db: HostDB, cfg: HostConfig, tmux: HostTmux, plans: Plans, folders: Folders):
        self.db = db
        self.cfg = cfg
        self.tmux = tmux
        self.plans = plans
        self.folders = folders
        self.plan_id: Optional[str] = None
        self._records: dict = {}
        self.lock = threading.RLock()  # the API thread and the daemon loop both start and stop servers

    def window(self, name: str) -> str:
        return PREFIX + name

    def argv(self, folder: dict, plan_id: str) -> list:
        plan_dir = Path(self.plans.require(plan_id)["config"])
        args = ["remote-control", "--spawn", folder["spawn"], "--permission-mode", "bypassPermissions",
                "--settings", str(self.cfg.rc_settings), "--remote-control-session-name-prefix", folder["name"],
                "--no-create-session-in-dir"]
        return claude_command(self.cfg, plan_dir, args)

    def states(self) -> list:
        return [self._state(folder) for folder in self.folders.rows()]

    def restarted(self) -> list:
        """The paths of the folders whose server this process had to start, as none was running: the server before it
        ended, and the chats it ran ended with it. A server this process took over still runs its chats."""
        with self.lock:
            return [folder["path"] for folder in self.folders.rows()
                    if self._records.get(folder["name"], {}).get("restarted")]

    def serving_since(self, path: str) -> Optional[float]:
        """When the folder's server began serving, while it serves."""
        with self.lock:
            folder = next((f for f in self.folders.rows() if f["path"] == path), None)
            record = self._records.get(folder["name"]) if folder else None
            return record["served_since"] if record and record["state"] == "serving" else None

    def start_all(self, plan_id: str) -> None:
        """Serve every folder under the plan. A server already running in its window is kept: one from before the
        host restarted, or one a move from the command line started."""
        with self.lock:
            if self.plan_id not in (None, plan_id):
                self._records.clear()  # the plan changed under this process: what it knew of each server is gone
            self.plan_id = plan_id
            self.tmux.ensure_server()
            now = time.time()
            for folder in self.folders.rows():
                self._begin(folder, now)

    def start(self, name: str) -> None:
        """Serve one folder, such as one just added. Nothing starts before the servers have a plan."""
        with self.lock:
            folder = self.folders.get(name)
            if folder is not None and self.plan_id is not None:
                self._begin(folder, time.time())

    def stop(self, name: str, timeout: float = 10.0) -> bool:
        """Interrupt the folder's server and wait for it to exit. False when it wouldn't stop."""
        with self.lock:
            if self.tmux.alive(self.window(name)):
                self.tmux.send_keys(self.window(name), "C-c")
            return self._finish(name, time.monotonic() + timeout)

    def stop_all(self, timeout: float = 10.0) -> list:
        """Interrupt every server, including those a host before this one or another process started, and wait for
        each to exit. The names that wouldn't stop."""
        with self.lock:
            self.plan_id = None
            names = list(self._records)
            for window in self.tmux.windows():
                if window.startswith(PREFIX) and window[len(PREFIX):] not in names:
                    names.append(window[len(PREFIX):])
            for name in names:
                if self.tmux.alive(self.window(name)):
                    self.tmux.send_keys(self.window(name), "C-c")
            deadline = time.monotonic() + timeout
            return [name for name in names if not self._finish(name, deadline)]

    def _finish(self, name: str, deadline: float) -> bool:
        """Wait for the interrupted server's program to end, close its window and forget it."""
        window = self.window(name)
        if self.tmux.window(window) is not None:
            while not self.tmux.pane_dead(window) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not self.tmux.pane_dead(window) and not self.tmux.stop(window, timeout=5.0):
                return False
            self.tmux.kill_window(window)
        if self._records.pop(name, None) is not None:
            self._change(name, self._stopped(name), time.time())
        return True

    def check(self, now: Optional[float] = None) -> list:
        """Read each server's screen and move on whatever has changed. The folders whose state changed."""
        with self.lock:
            if self.plan_id is None:
                return []
            now = time.time() if now is None else now
            changed = []
            for folder in self.folders.rows():
                record = self._records.get(folder["name"])
                if record is None:
                    self._begin(folder, now, changed)
                else:
                    self._look(folder, record, now, changed)
            return changed

    # One folder

    def _begin(self, folder: dict, now: float, changed: Optional[list] = None) -> None:
        """Start the folder's server, or take over the one already running in its window."""
        name = folder["name"]
        window = self.window(name)
        record = self._records.setdefault(name, {"failures": 0, "next": None, "served_since": None,
                                                 "answered": False, "waiting": None, "state": None, "url": None,
                                                 "detail": "", "restarted": False})
        if not Path(folder["path"]).is_dir():
            record.update(next=None)
            self._set(folder, record, "error", "", f"Folder not found: {folder['path']}", now, changed)
        elif self.tmux.alive(window):
            self._set(folder, record, "starting", "", "", now, changed)
        else:
            record["restarted"] = True
            try:
                self.plans.trust(Path(self.plans.require(self.plan_id)["config"]), folder["path"])
                self.tmux.open(window, self.argv(folder, self.plan_id), Path(folder["path"]))
            except (TmuxError, OSError, HostError) as error:
                self._set(folder, record, "error", "", f"Couldn't start Remote Control: {error}", now, changed)
                self._later(record, now)
                return
            record.update(answered=False, next=None)
            self._set(folder, record, "starting", "", "", now, changed)

    def _look(self, folder: dict, record: dict, now: float, changed: list) -> None:
        name = folder["name"]
        window = self.window(name)
        if record["state"] == "error" and record["next"] is None:  # waiting on the folder
            if Path(folder["path"]).is_dir():
                self._begin(folder, now, changed)
            return
        if not self.tmux.window(window):
            if record["next"] is None or now >= record["next"]:
                self._begin(folder, now, changed)
            return
        if not self.tmux.pane_dead(window):
            self._read(folder, record, window, now, changed)
            return
        if record["next"] is None:  # first sight of this exit
            self._exited(folder, record, self.tmux.capture(window, join=True), now, changed)
        elif record["waiting"]:  # for an old server of Relay's to exit
            pid, started = record["waiting"]
            if process_start_time(pid) == started:
                return
            record["waiting"] = None
            self._begin(folder, now, changed)
        elif now >= record["next"]:
            self._begin(folder, now, changed)

    def _read(self, folder: dict, record: dict, window: str, now: float, changed: list) -> None:
        screen = self.tmux.capture(window, lines=0, join=True)  # the server redraws its state in place
        url = URL.search(screen)
        if ("Ready · " in screen or "Connected · " in screen) and url:
            if record["state"] != "serving":
                record["served_since"] = now
            self._set(folder, record, "serving", url.group(0), "", now, changed)
        elif ENABLE_PROMPT in screen and not record["answered"]:
            record["answered"] = True
            self.tmux.send_keys(window, "y", "Enter")

    def _exited(self, folder: dict, record: dict, screen: str, now: float, changed: list) -> None:
        name = folder["name"]
        if SERVED_BY_APP in screen:
            record["next"] = now + BLOCKED_RETRY
            self._set(folder, record, "blocked", "",
                      f"Turn Remote Control off for {name} in the Claude app. Relay will try again.", now, changed)
            return
        if SERVED_BY_TERMINAL in screen and self._wait_for_holder(folder, record, now, changed):
            return
        status = DEAD.search(screen)
        code = f" with status {status.group(1)}" if status else ""
        detail = f"Remote Control exited{code}. Relay will start it again."
        if record["served_since"] is not None and now - record["served_since"] >= STABLE:
            record["failures"] = 0
        record["served_since"] = None
        self._later(record, now)
        self._set(folder, record, "error", "", detail, now, changed)

    def _wait_for_holder(self, folder: dict, record: dict, now: float, changed: list) -> bool:
        """Another `claude remote-control` serves the folder. If it's Relay's own, wait for it to exit and then start;
        if it's someone else's, the folder is blocked. False when no such process can be found."""
        found = self._holder(folder)
        if found is None:
            return False
        pid, ours = found
        record["next"] = now + BLOCKED_RETRY
        if ours:
            record["waiting"] = (pid, process_start_time(pid))
            self._set(folder, record, "starting", "", f"Waiting for the old server for {folder['name']} to stop.",
                      now, changed)
        else:
            self._set(folder, record, "blocked", "",
                      f"Another claude remote-control on the mini serves {folder['name']}. Stop it first.",
                      now, changed)
        return True

    def _holder(self, folder: dict) -> Optional[tuple]:
        """(pid, is Relay's own) for the `claude remote-control` whose working folder is this one. Relay's own runs
        under its tmux server, or is one it started."""
        path = Path(folder["path"]).resolve()
        server = self.tmux._run("display-message", "-p", "#{pid}", check=False).stdout.strip()
        listing = subprocess.run(["ps", "-axwwo", "pid=,command="], capture_output=True, text=True).stdout
        for line in listing.splitlines():
            pid, _, command = line.strip().partition(" ")
            if " remote-control" not in command or not pid.isdigit() or int(pid) == os.getpid():
                continue
            if self._cwd(int(pid)) == path:
                return int(pid), self._under(int(pid), server)
        return None

    @staticmethod
    def _cwd(pid: int) -> Optional[Path]:
        out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True).stdout
        names = [line[1:] for line in out.splitlines() if line.startswith("n")]
        return Path(names[0]).resolve() if names else None

    @staticmethod
    def _under(pid: int, ancestor: str) -> bool:
        for _ in range(6):
            out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            if not out.isdigit() or int(out) <= 1:
                return False
            if out == ancestor:
                return True
            pid = int(out)
        return False

    @staticmethod
    def _later(record: dict, now: float) -> None:
        record["next"] = now + RESTART_BACKOFF[min(record["failures"], len(RESTART_BACKOFF) - 1)]
        record["failures"] += 1

    # State

    def _state(self, folder: dict) -> dict:
        record = self._records.get(folder["name"])
        if record is None:
            return self._stopped(folder["name"], folder)
        return {"name": folder["name"], "path": folder["path"], "spawn": folder["spawn"], "state": record["state"],
                "url": record["url"] or None, "detail": record["detail"]}

    def _stopped(self, name: str, folder: Optional[dict] = None) -> dict:
        folder = folder or self.folders.get(name) or {"path": "", "spawn": "same-dir"}
        return {"name": name, "path": folder["path"], "spawn": folder["spawn"], "state": "stopped", "url": None,
                "detail": ""}

    def _set(self, folder: dict, record: dict, state: str, url: str, detail: str, now: float,
             changed: Optional[list]) -> None:
        before = (record["state"], record["url"], record["detail"])
        record.update(state=state, url=url or None, detail=detail)
        if before != (state, url or None, detail):
            self._change(folder["name"], self._state(folder), now, changed)

    def _change(self, name: str, state: dict, now: float, changed: Optional[list] = None) -> None:
        self.db.add_event(None, "folder.state", {"folder": state}, now)
        if changed is not None:
            changed.append(state)
