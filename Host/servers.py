"""One `claude remote-control` server for each served folder, under the current plan, each in a tmux window named
`rc-<folder>`. The state of each is read off its screen and kept in memory: the daemon is the only writer."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Optional

from Contracts.tmux_session import TmuxError
from Host.config import HostConfig
from Host.db import HostDB
from Host.folders import Folders
from Host.plans import Plans, claude_command
from Host.tmux import HostTmux

RESTART_BACKOFF = (1.0, 5.0, 30.0, 120.0, 300.0)
BLOCKED_RETRY = 300.0
STABLE = 60.0  # a server that has served this long before it exits starts the backoff again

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

    def window(self, name: str) -> str:
        return "rc-" + name

    def argv(self, folder: dict, plan_id: str) -> list:
        plan_dir = Path(self.plans.require(plan_id)["config"])
        args = ["remote-control", "--spawn", folder["spawn"], "--permission-mode", "bypassPermissions",
                "--settings", str(self.cfg.rc_settings), "--remote-control-session-name-prefix", folder["name"],
                "--no-create-session-in-dir"]
        return claude_command(self.cfg, plan_dir, args)

    def states(self) -> list:
        return [self._state(folder) for folder in self.folders.rows()]

    def start_all(self, plan_id: str) -> None:
        """Serve every folder under the plan. A server already running in its window, from before the host
        restarted, is kept."""
        self.plan_id = plan_id
        self.tmux.ensure_server()
        now = time.time()
        for folder in self.folders.rows():
            self._begin(folder, now)

    def stop_all(self, timeout: float = 10.0) -> list:
        """Interrupt every server and wait for each to exit. The names that wouldn't stop."""
        self.plan_id = None
        running = [name for name in self._records if self.tmux.alive(self.window(name))]
        for name in running:
            self.tmux.send_keys(self.window(name), "C-c")
        deadline = time.monotonic() + timeout
        stuck = []
        for name in running:
            window = self.window(name)
            while not self.tmux.pane_dead(window) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not self.tmux.pane_dead(window) and not self.tmux.stop(window, timeout=5.0):
                stuck.append(name)
        for name in list(self._records):
            if name not in stuck:
                self.tmux.kill_window(self.window(name))
                self._records.pop(name)
                self._change(name, self._stopped(name), time.time())
        return stuck

    def check(self, now: Optional[float] = None) -> list:
        """Read each server's screen and move on whatever has changed. The folders whose state changed."""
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
                                                 "answered": False, "state": None, "url": None, "detail": ""})
        if not Path(folder["path"]).is_dir():
            record.update(next=None)
            self._set(folder, record, "error", "", f"Folder not found: {folder['path']}", now, changed)
        elif self.tmux.alive(window):
            self._set(folder, record, "starting", "", "", now, changed)
        else:
            try:
                self.tmux.open(window, self.argv(folder, self.plan_id), Path(folder["path"]))
            except (TmuxError, OSError) as error:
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
            self._begin(folder, now, changed)
            return
        if not self.tmux.pane_dead(window):
            self._read(folder, record, window, now, changed)
            return
        if record["next"] is None:  # first sight of this exit
            self._exited(folder, record, self.tmux.capture(window, join=True), now, changed)
        elif now >= record["next"]:
            self._begin(folder, now, changed)

    def _read(self, folder: dict, record: dict, window: str, now: float, changed: list) -> None:
        screen = self.tmux.capture(window, join=True)
        url = URL.search(screen)
        if "Connected · " in screen and url:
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
        status = DEAD.search(screen)
        code = f" with status {status.group(1)}" if status else ""
        if SERVED_BY_TERMINAL in screen:
            detail = f"Another claude remote-control is already serving {name}. Relay will try again."
        else:
            detail = f"Remote Control exited{code}. Relay will start it again."
        if record["served_since"] is not None and now - record["served_since"] >= STABLE:
            record["failures"] = 0
        record["served_since"] = None
        self._later(record, now)
        self._set(folder, record, "error", "", detail, now, changed)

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
