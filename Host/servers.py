"""One `claude remote-control` server for each served folder, under the current plan, each in the tmux window the
folders table names for it (Host.folders.window_name), started in that folder and nowhere else. The state of each is
read off its screen and kept in memory, by the daemon. A move from the command line stops and starts the windows
itself, and the daemon takes them over afterwards. A server counts as stopped only once it, and every chat it
started, has ended: a chat is a program of its own, which a stopping server gives up to 30 seconds. Each look notes
what each server runs, so that what one that ended unseen left running is ended before its chats come back, or a move
starts them again (left_over): one conversation never has two programs."""
from __future__ import annotations

import logging
import os
import re
import signal
import threading
import time
from pathlib import Path
from typing import Optional

from Contracts.tmux_session import TmuxError
from Host import HostError, access, processes
from Host.config import HostConfig
from Host.db import HostDB
from Host.folders import PREFIX, Folders, server_window
from Host.overlay import approvals, rc_settings_current
from Host.plans import Plans, claude_command, plural
from Host.screen import ENABLE_ASK
from Host.tmux import HostTmux

log = logging.getLogger("relay.host")

RESTART_BACKOFF = (1.0, 5.0, 30.0, 120.0, 300.0)
BLOCKED_RETRY = 300.0
STOP_GRACE = 45.0  # a stopping server gives its chats 30 s to end, then archives them: Relay waits that and more
END_WAIT = 5.0     # after the grace, for what's left to go on SIGTERM, then on SIGKILL
STABLE = 60.0  # a server that has served this long before it exits starts the backoff again
# How long after a folder's server died unseen a start refused as served by a terminal, with no such server on the mini,
# is the dead server's registration with Claude's service, which 2.1.332 kept about three minutes after a kill -9: the
# mini's restart is one, and the host's first start after it counts as the moment it died (UNSTOPPED). Refused so for
# longer than this, something else is wrong, and the folder is in error.
REGISTERED_FOR = 5 * 60.0
REGISTERED_RETRY = 20.0  # while it lasts, a start is tried this often, so the folder serves within seconds of its end
REGISTERED = "Waiting for the old Remote Control registration to expire (about 3 minutes)."
DOWN = "server_down:"  # the setting, per folder, for when it lost its server
# The setting, per folder, true from when its server starts, or Relay takes it over, until Relay stops it (_finish): one
# that's true when the host starts with no server running has ended unseen, as in a restart of the mini, and left its
# registration with Claude's service behind.
UNSTOPPED = "server_unstopped:"
LEFT = "server_left:"  # and, beside it, what its servers that ended unseen ran, as Relay last saw it: {pid: start}
# In the arguments of each chat a server starts, whatever binary runs it: 2.1.330 starts them with `--print --sdk-url
# <url> --session-id <id>` (hunt 1B §6), where neither the binary's path nor the local conversation ID need appear.
SDK_URL = "--sdk-url"

SERVED_BY_APP = "already served by the Claude app"
SERVED_BY_TERMINAL = "already served by a terminal"
# Claude Code 2.1.330 keeps the settings file's hash from a server's start, and each chat asked for once the content
# differs fails: "Session failed: Error: The settings file <path> has changed since Remote Control started, so this
# session did not start."
SETTINGS_CHANGED = "has changed since Remote Control started"
REFUSING = "Its settings changed, so new chats here fail until Relay starts it again, once no reply is under way."
STUCK = ("Its server wouldn't stop to take Relay's settings, so new chats here fail. Restart Relay Host on the mini to "
         "try again: python3 -m Host install")
URL = re.compile(r"https://claude\.ai/code\?environment=\S+")
DEAD = re.compile(r"Pane is dead \(status (\d+)")
SIGNALLED = re.compile(r"Pane is dead \(signal (\d+)")  # tmux's note of a program a signal ended


def _started(pid: Optional[int]) -> Optional[float]:
    """When the process started, to the second: now, less how long it has run. None when Relay can't tell."""
    try:
        ran = processes.elapsed(pid) if pid else None
    except processes.Unlisted:
        return None
    return None if ran is None else time.time() - ran


def _alive(family: Optional[dict]) -> Optional[dict]:
    """Those of the processes that still run: the same pid, started at the same time. None when Relay can't tell,
    as their listing failed, or ps fails now: never taken for gone."""
    if family is None:
        return None
    if not family:
        return {}
    try:
        now = {found.pid: found.started for found in processes.listing()}
    except processes.Unlisted:
        return None
    return {pid: started for pid, started in family.items() if processes.same_start(now.get(pid), started)}


def _end(family: Optional[dict]) -> bool:
    """End what's left of the processes: SIGTERM, then SIGKILL, only to those known to be the ones listed. False if
    any survives both, or Relay can't tell. The wait for them asks ps only while the kernel has one of their pids."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        alive = _alive(family)
        if not alive:
            return alive == {}
        for pid in alive:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + END_WAIT
        while not all(map(processes.gone, family)) and _alive(family) and time.monotonic() < deadline:
            time.sleep(0.1)
    return _alive(family) == {}


def _served_elsewhere(name: str, known: bool) -> str:
    """Why a folder is blocked while another `claude remote-control` on the mini serves it: someone else's, or, when
    not `known`, one Relay couldn't tell whose (Servers._wait_for_holder)."""
    served = f"Another claude remote-control on {access.where()} serves {name}"
    if not known:
        return f"{served}, and Relay couldn't tell whose. Relay will try again."
    return f"{served}. Stop it, and Relay serves it again within {plural(BLOCKED_RETRY / 60, 'minute')}."


def server_args(spawn: str, settings: Path, prefix: str, mode: str = "bypassPermissions") -> list:
    """claude's arguments for a Remote Control server: chats spawned as `spawn`, in `mode` (bypass, unless the Mac
    asks: server_mode) with the settings file, named after the prefix, and no empty chat made at its start."""
    return ["remote-control", "--spawn", spawn, "--permission-mode", mode, "--settings", str(settings),
            "--remote-control-session-name-prefix", prefix, "--no-create-session-in-dir"]


def server_mode(approvals: str) -> str:
    """The mode a server's chats start in when Claude's apps don't say: bypass, or Manual on a Mac that asks."""
    return "bypassPermissions" if approvals == "bypass" else "manual"


def serving(screen: str) -> Optional[str]:
    """The environment's link, when the server's screen says it serves: Ready (with --no-create-session-in-dir) or
    Connected, with the link. The screen as it is now: the server redraws its state in place."""
    url = URL.search(screen)
    return url.group(0) if url and ("Ready \u00b7 " in screen or "Connected \u00b7 " in screen) else None


def family_in(listed: list, root: Optional[int], binary: Optional[str]) -> dict:
    """The program `root`, from the mini's programs as `listed`, and every program under it that's one of its chats:
    one whose arguments hold the claude binary, or --sdk-url, which a server starts each chat with whatever binary runs
    it. {pid: start time}; empty when no program has that pid."""
    children = {}
    for found in listed:
        children.setdefault(found.parent, []).append(found)
    family = {found.pid: found.started for found in listed if found.pid == root}
    below = [root] if family else []
    while below:
        for found in children.get(below.pop(), ()):
            below.append(found.pid)
            if (binary and binary in found.args) or SDK_URL in found.args:
                family[found.pid] = found.started
    return family


def family_of(tmux: HostTmux, window: str, binary: Optional[str]) -> Optional[dict]:
    """The program running in the window and the chats under it (family_in), as {pid: start time}. None when the
    mini's programs can't be listed, after a few tries."""
    root = tmux.pane_pid(window)
    for attempt in range(3):
        try:
            listed = processes.listing()
            break
        except processes.Unlisted as error:
            if attempt == 2:
                log.warning("couldn't list the server for %s's chats: %s", window, error)
                return None
            time.sleep(0.2)
    return family_in(listed, root, binary)


def wait_out(tmux: HostTmux, window: str, deadline: float, family: dict, label: str, grace: float) -> bool:
    """Wait until the deadline (time.monotonic) for an interrupted server and the chats it started to end. Past it,
    what's left is ended: the window's program on SIGTERM, then SIGKILL, and the rest of them likewise. The window is
    closed once they're gone. False if any of them wouldn't end. `label` and `grace` name the server and its wait in
    the warning."""
    gone = lambda: tmux.pane_dead(window) and _alive(family) == {}
    if tmux.window(window) is None:
        return True
    while not gone() and time.monotonic() < deadline:
        time.sleep(0.1)
    if not gone():
        log.warning("the server for %s and its chats hadn't stopped after %.0f seconds, so Relay ends them",
                    label, grace)
        if not tmux.pane_dead(window) and not tmux.stop(window, timeout=END_WAIT):
            return False
        if not _end(family):
            return False
    tmux.kill_window(window)
    return True


def _under(pid: int, ancestor: Optional[int], parents: dict) -> bool:
    """Whether the process runs under the ancestor, within six generations."""
    for _ in range(6):
        pid = parents.get(pid, 1)
        if pid <= 1:
            return False
        if pid == ancestor:
            return True
    return False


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
        self.stop_grace = STOP_GRACE

    window = staticmethod(server_window)

    def argv(self, folder: dict, plan_id: str) -> list:
        plan_dir = Path(self.plans.require(plan_id)["config"])
        return claude_command(self.cfg, plan_dir, server_args(folder["spawn"], self.cfg.rc_settings, folder["name"],
                                                              mode=server_mode(approvals(self.cfg))))

    def states(self) -> list:
        return [self._state(folder) for folder in self.folders.rows()]

    def running(self) -> list:
        """The windows of Relay's tmux where a server runs, whichever host or command started it."""
        return [window for window in self.tmux.windows() if window.startswith(PREFIX) and self.tmux.alive(window)]

    # Refusals (HostApp.settle_restarts). Each reads and changes the servers under the lock, and only for folders
    # still served: a folder removed meanwhile is never named again, nor its state posted.

    def _served(self) -> list:
        """(folder, record) for each served folder Relay looks after. Under the lock."""
        return [(folder, self._records[folder["name"]]) for folder in self.folders.rows()
                if folder["name"] in self._records]

    def refusing(self) -> list:
        """The folders whose server refused a chat because the settings file changed after it started, and that
        neither started again since nor was settled: such a server starts no chat until the file holds what it
        started on, or it starts again. Not one that wouldn't stop to (stuck)."""
        with self.lock:
            return sorted(folder["name"] for folder, record in self._served()
                          if record["refusing"] in ("seen", "restart"))

    def written_back(self, held: bool = False) -> None:
        """Relay's own bytes are back in the file. A server started on them takes chats again: a refusal on its
        screen from now on is a new one. One started on other bytes is held to those, so from now on it refuses
        every chat, and one already waiting to start again refused with Relay's bytes in place: both need starting
        again (restart_pending). With `held`, the file every server runs on while a settings restart waits is back
        instead (HostApp._held): each of them started on it, so each takes chats again."""
        with self.lock:
            for _, record in self._served():
                if held:
                    if record["refusing"] == "seen":
                        record["refusing"] = None
                elif record["relays_bytes"] is False and record["refusing"] is None:
                    record["refusing"] = "seen"
                elif record["relays_bytes"] is not False and record["refusing"] == "seen":
                    record["refusing"] = None

    def stuck(self, names: list) -> list:
        """These folders' servers wouldn't stop when the folders started again, so they can't take Relay's settings:
        each says so, and isn't started again for them until the host next starts. The folders marked."""
        with self.lock:
            now, marked = time.time(), []
            for folder, record in self._served():
                if folder["name"] in names and record["refusing"]:
                    record["refusing"] = "stuck"
                    self._set(folder, record, "error", "", STUCK, now, None)
                    marked.append(folder["name"])
            return marked

    def restart_pending(self, names: list) -> None:
        """These servers refuse chats with the file as Relay writes it, so only starting again cures them: until
        then each folder says it takes no new chats."""
        with self.lock:
            now = time.time()
            for folder, record in self._served():
                if folder["name"] in names and record["refusing"] in ("seen", "restart"):
                    record["refusing"] = "restart"
                    self._set(folder, record, "starting", "", REFUSING, now, None)

    def reached(self) -> Optional[float]:
        """Since when Claude's service has answered the mini: the earliest time from which a folder's server has
        served, or been turned away as another serves its folder, which takes an answer from the service too. None
        while no server has, as with no network yet, or while another thread stops one; 0 when no server is looked
        after, so nothing can say, and the network counts as up."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            records = [record for _, record in self._served()]
            times = [record["reached"] for record in records if record["reached"] is not None]
            return 0.0 if not records else min(times) if times else None
        finally:
            self.lock.release()

    def ended(self, grace: float, unserved: float, now: Optional[float] = None) -> dict:
        """The folders whose earlier server's chats are due to be looked at (Sessions.revive), each with the start of
        the server now running there, or None when none runs: a chat Relay last saw start before that ended with an
        earlier server, which sends no hook for its chats. A folder is due once its server has served for `grace`, as
        a server started again brings back its own chats first, or once it has gone `unserved` seconds without a
        server that serves. Skipped while another thread stops a server."""
        now = time.time() if now is None else now
        if not self.lock.acquire(blocking=False):
            return {}
        try:
            due = {}
            for folder in self.folders.rows():
                record = self._records.get(folder["name"])
                if record is None:
                    continue  # not looked after: no plan, or stopped
                if record["state"] == "serving":
                    if now - record["served_since"] >= grace and record["started"] is not None:
                        due[folder["path"]] = record["started"]
                elif record["down_since"] is not None and now - record["down_since"] >= unserved:
                    if not self.tmux.alive(self.window(folder)):
                        due[folder["path"]] = None
                    elif record["started"] is not None:
                        due[folder["path"]] = record["started"]
            return due
        finally:
            self.lock.release()

    def start_all(self, plan_id: str) -> None:
        """Serve every folder under the plan. A server already running in its window is kept: one from before the
        host restarted, or one a move from the command line started."""
        with self.lock:
            if self.plan_id not in (None, plan_id):
                self._records.clear()  # the plan changed under this process: what it knew of each server is gone
            self.plan_id = plan_id
            now = time.time()
            for folder in self.folders.rows():
                self._begin(folder, now)

    def start(self, name: str) -> None:
        """Serve one folder, such as one just added. Nothing starts before the servers have a plan."""
        with self.lock:
            folder = self.folders.get(name)
            if folder is not None and self.plan_id is not None:
                self._begin(folder, time.time())

    def stop(self, name: str) -> bool:
        """Interrupt the folder's server and wait for it and its chats to end. False when they wouldn't."""
        folder = self.folders.get(name)
        return folder is None or not self._stop({self.window(folder): name})

    def stop_all(self) -> list:
        """Interrupt every server, including those a host before this one or another process started, and wait for
        each, and its chats, to end, then end what a folder's earlier server that ended unseen left running (_finish).
        The folders, or the windows no folder has, that wouldn't stop."""
        with self.lock:
            self.plan_id = None
            folders = {self.window(folder): folder["name"] for folder in self.folders.rows()}
            servers = {window: name for window, name in folders.items() if name in self._records}
            for window in self.tmux.windows():
                if window.startswith(PREFIX):
                    servers.setdefault(window, folders.get(window))
            return self._stop(servers)

    def _stop(self, servers: dict) -> list:
        """Ctrl-C each server, as at its terminal, and wait for it and the chats it started to end: past the grace,
        what's left is ended. `servers` maps each window to its folder's name, or to None for a window no folder
        has. The names, or those windows, that still wouldn't stop."""
        with self.lock:
            families, unwatched = {}, []
            for window, name in servers.items():
                if self.tmux.alive(window):
                    family = self._family(window)  # before the server lets go of its chats
                    if family is None:  # they couldn't be watched to their end: it serves on, stuck
                        log.warning("couldn't list the mini's programs, so the server for %s wasn't stopped",
                                    name or window)
                        unwatched.append(window)
                        continue
                    families[window] = family
                    self.tmux.send_keys(window, "C-c")
            deadline = time.monotonic() + self.stop_grace
            stuck = unwatched + [window for window, name in servers.items() if window not in unwatched
                                 and not self._finish(window, name, deadline, families.get(window, {}))]
            return [servers[window] or window for window in stuck]

    def _finish(self, window: str, name: Optional[str], deadline: float, family: dict) -> bool:
        """Wait for the interrupted server and its chats to end (wait_out), close its window, end what the folder's
        earlier servers left running (_end_left), and forget its folder's."""
        if not wait_out(self.tmux, window, deadline, family, name or window, self.stop_grace):
            return False
        if name is not None:
            if not self._end_left(name):
                log.warning("what an earlier server for %s left running wouldn't end", name)
                return False
            self.db.set_setting(DOWN + name, None)  # stopped by hand, not lost
            self.db.set_setting(UNSTOPPED + name, None)  # and it let go of its registration
            if self._records.pop(name, None) is not None:
                self._change(name, self._stopped(name), time.time())
        return True

    def _binary(self, window: str) -> Optional[str]:
        """The claude binary the server in the window was started with, which tmux keeps: one started before the pinned
        Claude Code last changed runs the one before, and starts its chats from it (Host.updater). The pinned binary
        when that can't be read, and None without it."""
        words = self.tmux.started_with(window) or []
        if "remote-control" in words[1:]:
            return words[words.index("remote-control") - 1]
        try:
            return self.cfg.claude()
        except Exception:  # without the binary's name, a chat is known by --sdk-url alone
            return None

    def _family(self, window: str) -> Optional[dict]:
        """The server running in the window and the chats it started (family_of)."""
        return family_of(self.tmux, window, self._binary(window))

    # What a server that ended unseen left running

    def _note_families(self, now: float) -> None:
        """Note what each server Relay read this look runs: the server and its chats (family_in), from one listing of
        the mini's programs. Should a server end unseen, in a crash, its chats can run on out of its pane, and what it
        ran is kept for them to be ended (_lost). A listing that fails keeps what was noted last."""
        live = [(folder, record) for folder, record in self._served() if record["read"] == now]
        if not live:
            return
        try:
            listed = processes.listing()
        except processes.Unlisted:
            return
        for folder, record in live:
            if record["pane"] is None:  # the same for as long as the server runs
                window = self.window(folder)
                record["pane"] = (self.tmux.pane_pid(window), self._binary(window))
            record["family"] = family_in(listed, *record["pane"])

    def _lost(self, name: str, record: dict) -> None:
        """The folder's server has ended without Relay stopping it: what it ran, as last noted, is kept beside the
        folder's server_down record, through a restart of the host, until it's ended (left_over, _finish)."""
        if record["family"]:
            self._set_left(name, {**self._left(name), **record["family"]})
            record["family"] = {}

    def _left(self, name: str) -> dict:
        """What the folder's servers that ended unseen ran, and may have left running: {pid: start time}."""
        left = self.db.setting(LEFT + name)
        return {int(pid): started for pid, started in left.items() if str(pid).isdigit() and isinstance(started, str)
                } if isinstance(left, dict) else {}

    def _set_left(self, name: str, left: dict) -> None:
        self.db.set_setting(LEFT + name, {str(pid): started for pid, started in left.items()} if left else None)

    def _end_left(self, name: str) -> bool:
        """End what the folder's servers that ended unseen left running (_end), and forget it once it's gone. False
        while any of it survives, or Relay can't tell."""
        left = self._left(name)
        running = _alive(left)
        if running:
            log.warning("the server for %s ended unseen and left %s running, so Relay ends %s", name,
                        "a program" if len(running) == 1 else f"{len(running)} programs",
                        "it" if len(running) == 1 else "them")
            if not _end(running):
                return False
        elif running is None:
            return False
        if left:
            self._set_left(name, {})
        return True

    def left_running(self, paths) -> dict:
        """Of these folders, those whose servers that ended unseen left programs that still run (_left), each True,
        and those where Relay can't tell, each None: the mini's programs can't be listed, or another thread stops a
        server meanwhile."""
        if not self.lock.acquire(blocking=False):
            return dict.fromkeys(paths)
        try:
            found = {}
            for folder in self.folders.rows():
                if folder["path"] in paths:
                    alive = _alive(self._left(folder["name"]))
                    if alive is None or alive:
                        found[folder["path"]] = None if alive is None else True
            return found
        finally:
            self.lock.release()

    def left_over(self, due: dict) -> dict:
        """Those of the folders due to have their chats looked at (ended) whose earlier servers left nothing running,
        once what each left has been ended (_end_left): a chat whose server died can run on without it, and bringing
        its conversation back beside that would give it two programs. A folder whose leftovers won't end, or can't be
        seen to, waits for the next look. Skipped while another thread stops a server."""
        if not self.lock.acquire(blocking=False):
            return {}
        try:
            return {folder["path"]: due[folder["path"]] for folder in self.folders.rows()
                    if folder["path"] in due and self._end_left(folder["name"])}
        finally:
            self.lock.release()

    def check(self, now: Optional[float] = None) -> list:
        """Read each server's screen and move on whatever has changed. The folders whose state changed. Skipped while
        another thread stops a server, which can take a while: the next check comes round in seconds."""
        if not self.lock.acquire(blocking=False):
            return []
        try:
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
            self._note_families(now)
            return changed
        finally:
            self.lock.release()

    # One folder

    def _begin(self, folder: dict, now: float, changed: Optional[list] = None) -> None:
        """Start the folder's server, or take over the one already running in its window."""
        name = folder["name"]
        window = self.window(folder)
        record = self._records.get(name)
        if record is None:
            # When the folder lost its server, if it has: the store keeps it across a restart of the host.
            down = self.db.setting(DOWN + name)
            # What the server runs, as last noted (family), from its pane's pid and binary (pane), at the last look that
            # read its screen (read): _note_families.
            record = self._records[name] = {
                "failures": 0, "next": None, "served_since": None, "answered": False, "waiting": None,
                "state": None, "url": None, "detail": "", "started": None, "taken_over": False, "down_since": down,
                "refusals": 0, "refusing": None, "relays_bytes": None, "reached": None, "family": {}, "pane": None,
                "read": None, "died": None}
        if not Path(folder["path"]).is_dir():
            record.update(next=None)
            self._down(name, record, now)
            log.info("%s isn't served: there's no folder at %s", name, folder["path"])
            self._set(folder, record, "error", "", f"Folder not found: {folder['path']}", now, changed)
        elif self.tmux.alive(window):
            self._note_start(name, record, _started(self.tmux.pane_pid(window)))
            self._unstopped(name)
            record.update(taken_over=True, pane=None)
            log.info("took over the server already running for %s", name)
            self._set(folder, record, "starting", "", "", now, changed)
        else:
            self._lost(name, record)  # its window has gone, and its server with it
            self._died(record, now)
            if record["state"] is None and self.db.setting(UNSTOPPED + name):
                record["died"] = now  # at this host's first look: the server before it ended unseen, as in a restart
            self._down(name, record, now)
            try:
                self.plans.trust(Path(self.plans.require(self.plan_id)["config"]), folder["path"])
                self._note_start(name, record, time.time())  # the server's chats can only start after this
                # What its chats are held to: Relay's own bytes, or a file someone changed (HostApp.settle_restarts).
                # Unknown for one taken over.
                record["relays_bytes"] = rc_settings_current(self.cfg)
                self.tmux.open(window, self.argv(folder, self.plan_id), Path(folder["path"]))
            except (TmuxError, OSError, HostError) as error:
                self._note_start(name, record, None)
                log.warning("couldn't start the server for %s: %s", name, error)
                self._set(folder, record, "error", "", f"Couldn't start Remote Control: {error}", now, changed)
                self._later(record, now)
                return
            log.info("started the server for %s under plan %s", name, self.plan_id)
            self._unstopped(name)
            record.update(answered=False, next=None, taken_over=False, refusals=0, refusing=None, pane=None)
            self._set(folder, record, "starting", "", "", now, changed)

    def _note_start(self, name: str, record: dict, started: Optional[float]) -> None:
        """When the folder's server now running started, or None when Relay can't tell: its chats start after this.
        The store keeps it too (Folders.server_started), for ingest to tell this server's chats from those an earlier
        server left running."""
        record["started"] = started
        self.folders.set_server_started(name, started)

    def _look(self, folder: dict, record: dict, now: float, changed: list) -> None:
        window = self.window(folder)
        if record["state"] == "error" and record["next"] is None and record["refusing"] != "stuck":  # on the folder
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
            try:
                running = processes.started(pid)
            except processes.Unlisted:
                return  # can't tell: it waits
            # Still running, or something with its pid whose start Relay never learned, for BLOCKED_RETRY at most.
            if running and (processes.same_start(running, started) or (not started and now < record["next"])):
                return
            record["waiting"] = None
            self._begin(folder, now, changed)
        elif now >= record["next"]:
            self._begin(folder, now, changed)

    def _read(self, folder: dict, record: dict, window: str, now: float, changed: list) -> None:
        record["read"] = now  # its server runs: what it runs is noted after this look (_note_families)
        screen = self.tmux.capture(window, lines=0, join=True)  # the server redraws its state in place
        # A refusal since the last look: one more on the screen than then. One that scrolled away counts no more.
        refusals = screen.count(SETTINGS_CHANGED)
        if refusals > record["refusals"]:
            record["refusing"] = record["refusing"] or "seen"
            log.warning("the server for %s refused a chat: its settings file changed after it started",
                        folder["name"])
        record["refusals"] = refusals
        url = serving(screen)
        taken_over, record["taken_over"] = record["taken_over"], False
        if record["refusing"] == "stuck":
            self._set(folder, record, "error", "", STUCK, now, changed)
        elif url and record["refusing"] == "restart":
            self._set(folder, record, "starting", "", REFUSING, now, changed)
        elif url:
            if record["state"] != "serving":
                # One taken over serving has served since about when it started, under the host before.
                record["served_since"] = record["started"] if taken_over and record["started"] else now
                self._up(folder["name"], record)
                log.info("the server for %s serves %s", folder["name"], url)
            self._set(folder, record, "serving", url, "", now, changed)
        elif ENABLE_ASK in screen and not record["answered"]:
            record["answered"] = True
            self.tmux.answer_yes(window)

    def _exited(self, folder: dict, record: dict, screen: str, now: float, changed: list) -> None:
        name = folder["name"]
        self._lost(name, record)
        self._died(record, now)
        self._down(name, record, now)
        status, signalled = DEAD.search(screen), SIGNALLED.search(screen)
        exited = (f"the server for {name} exited with status {status.group(1)}" if status else
                  f"the server for {name} was ended by signal {signalled.group(1)}" if signalled else
                  f"the server for {name} exited")
        if SERVED_BY_APP in screen:
            log.info("%s, and %s is blocked: the Claude app on the mini serves it, so Relay tries again in %s", exited,
                     name, plural(BLOCKED_RETRY / 60, "minute"))
            record["next"] = now + BLOCKED_RETRY
            # The mini's own Claude app: Charles has one on his MacBook and his phone too.
            self._set(folder, record, "blocked", "", f"The Claude app on {access.where()} serves {name}. Turn Remote Control "
                      f"off for it there, and Relay serves it again within {plural(BLOCKED_RETRY / 60, 'minute')}.",
                      now, changed)
            return
        if SERVED_BY_TERMINAL in screen:
            if self._wait_for_holder(folder, record, now, changed, exited):
                return
            if record["died"] is not None and now - record["died"] < REGISTERED_FOR:
                record["served_since"] = None  # it died once: a refusal now isn't a death that starts the wait again
                record["next"] = now + REGISTERED_RETRY  # not the backoff: this is a wait, not a failure
                log.info("%s: nothing on the mini serves %s, so its last server is still registered with Claude, and "
                         "Relay tries again in %s", exited, name, plural(REGISTERED_RETRY, "second"))
                self._set(folder, record, "starting", "", REGISTERED, now, changed)
                return
        code = f" with status {status.group(1)}" if status else ""
        detail = f"Remote Control exited{code}. Relay will start it again."
        if record["served_since"] is not None and now - record["served_since"] >= STABLE:
            record["failures"] = 0
        record["served_since"] = None
        self._later(record, now)
        log.info("%s, so Relay starts it again in %s", exited, plural(record["next"] - now, "second"))
        self._set(folder, record, "error", "", detail, now, changed)

    def _wait_for_holder(self, folder: dict, record: dict, now: float, changed: list, exited: str) -> bool:
        """Another `claude remote-control` serves the folder. If it's Relay's own, wait for it to exit and then start;
        if it's someone else's, or Relay can't tell whose, the folder is blocked for a while. False when no such
        process runs. `exited` says how the server that was refused ended, for the log."""
        found = self._holder(folder)
        if found is None:
            return False
        pid, ours = found
        name = folder["name"]
        record["next"] = now + BLOCKED_RETRY
        if ours:
            try:
                record["waiting"] = (pid, processes.started(pid))
            except processes.Unlisted:
                record["waiting"] = (pid, None)
            log.info("%s: its old server (pid %s) still serves %s, so Relay waits for it to stop", exited, pid, name)
            self._set(folder, record, "starting", "", f"Waiting for the old server for {name} to stop.", now,
                      changed)
        else:
            whose = f"pid {pid}" if pid is not None else "Relay couldn't tell whose"
            log.info("%s, and %s is blocked: another claude remote-control on the mini serves it (%s)", exited, name,
                     whose)
            self._set(folder, record, "blocked", "", _served_elsewhere(name, pid is not None), now, changed)
        return True

    def _holder(self, folder: dict) -> Optional[tuple]:
        """(pid, is Relay's own) for the `claude remote-control` whose working folder is this one. Relay's own runs
        under its tmux server, or is one it started. None when none runs. (None, False) when Relay can't tell, as the
        mini's programs, or a server's working folder, couldn't be read: never taken for no holder at all."""
        path = Path(folder["path"]).resolve()
        server = self.tmux.server_pid()
        try:
            listed = processes.listing()
        except processes.Unlisted as error:
            log.warning("couldn't list the mini's programs to see who serves %s: %s", folder["name"], error)
            return None, False
        parents = {found.pid: found.parent for found in listed}
        unread = False
        for found in listed:
            if " remote-control" not in found.args or found.pid == os.getpid():
                continue
            try:
                where = processes.cwd(found.pid)
            except processes.Unlisted as error:
                log.warning("couldn't read the working folder of pid %s: %s", found.pid, error)
                unread = True
                continue
            if where == path:
                return found.pid, _under(found.pid, server, parents)
        return (None, False) if unread else None

    @staticmethod
    def _died(record: dict, now: float) -> None:
        """The folder's server that served has ended unseen, a crash or a kill, now: Claude's service can keep its
        registration a while (REGISTERED_FOR)."""
        if record["served_since"] is not None:
            record["died"] = now

    def _down(self, name: str, record: dict, now: float) -> None:
        """The folder has no server that serves, from now if it hadn't already."""
        if record["down_since"] is None:
            record["down_since"] = now
            self.db.set_setting(DOWN + name, now)

    def _unstopped(self, name: str) -> None:
        """Note that a server runs for the folder, which Relay hasn't stopped (UNSTOPPED)."""
        if not self.db.setting(UNSTOPPED + name):
            self.db.set_setting(UNSTOPPED + name, True)

    def _up(self, name: str, record: dict) -> None:
        if record["down_since"] is not None:
            record["down_since"] = None
            self.db.set_setting(DOWN + name, None)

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
        if state not in ("serving", "blocked"):
            record["reached"] = None
        elif record["reached"] is None:  # Claude's service answered its server (reached)
            record["reached"] = now
        if before != (state, url or None, detail):
            self._change(folder["name"], self._state(folder), now, changed)

    def _change(self, name: str, state: dict, now: float, changed: Optional[list] = None) -> None:
        self.db.add_event(None, "folder.state", {"folder": state}, now)
        if changed is not None:
            changed.append(state)
