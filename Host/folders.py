"""The folders Relay serves: one Remote Control server runs for each, in a tmux window of its own whose name the
folders table keeps (window_name)."""
from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from pathlib import Path
from typing import Optional

from Host import HostError
from Host.config import HostConfig
from Host.db import HostDB

SPAWN_MODES = ("same-dir", "worktree")
# The folders a first run serves by itself: none. Relay for Mac asks which as it sets a Mac up, and Add folder adds
# more. (The first hosts served a fixed list of Charles's; a host that did keeps them, as seeding runs once.)
DEFAULT_FOLDERS: tuple = ()
PREFIX = "rc-"  # every window named so is a server
STARTED = "server_started:"  # the setting, per folder, for when its server now running started (Folders.server_started)


def window_name(name: str, path: str) -> str:
    """The window for a folder's server: rc-, the folder's name in plain lowercase letters, digits and dashes, and a
    short hash of its path, as in rc-c-sharp-3f9a1b. tmux reads formats in a window's name (C#Sharp would read as
    Crelayharp), and two folders of one name at two paths never share a window. A folder added by a host from before
    this keeps rc-<name>, the window its server already runs in (HostDB's FILLED)."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:24].strip("-") or "folder"
    return f"{PREFIX}{slug}-{hashlib.sha256(path.encode('utf-8')).hexdigest()[:6]}"


def login_window(plan_id: str) -> str:
    """The window a plan's sign-in runs in (Plans.signin_start)."""
    return f"login-{plan_id}"


def usage_window(plan_id: str) -> str:
    """The window of a plan's idle claude, which the usage probe asks for /usage (Host.usage_probe)."""
    return f"usage-{plan_id}"


def server_window(folder: dict) -> str:
    """The window of the folder's server, as the folders table keeps it. A row an older host added while this one
    runs names none: its server runs in rc-<name>, as the store fills it in when it next opens (HostDB FILLED)."""
    return folder.get("window") or PREFIX + folder["name"]


def folder_of(path: Optional[str], folders: list) -> Optional[Path]:
    """The deepest of the folders (resolved paths) that holds the path, or is it: the folder whose server ran a chat
    started there, in a worktree of its own or not."""
    if not path:
        return None
    path = Path(path).resolve()
    return max((f for f in folders if path == f or f in path.parents), key=lambda f: len(f.parts), default=None)


class Folders:
    def __init__(self, db: HostDB, cfg: HostConfig):
        self.db = db
        self.cfg = cfg

    def rows(self) -> list:
        rows = self.db.conn().execute("SELECT * FROM folders ORDER BY name").fetchall()
        return [dict(row) for row in rows]

    def get(self, name: str) -> Optional[dict]:
        row = self.db.conn().execute("SELECT * FROM folders WHERE name = ?", (name,)).fetchone()
        return None if row is None else dict(row)

    def add(self, path: str, spawn: str = "same-dir") -> dict:
        if spawn not in SPAWN_MODES:
            raise HostError(f"Relay can't spawn chats as {spawn}. Use one of: {', '.join(SPAWN_MODES)}.", 400)
        folder = Path(path).expanduser().resolve()
        if not folder.is_dir():
            raise HostError(f"There's no folder at {path}.", 400)
        name = folder.name
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM folders WHERE name = ?", (name,)).fetchone() is not None:
                raise HostError(f"Relay already serves a folder named {name}.", 409)
            conn.execute("INSERT INTO folders(name, path, spawn, added, window) VALUES (?, ?, ?, ?, ?)",
                         (name, str(folder), spawn, time.time(), window_name(name, str(folder))))
        return self.get(name)

    def remove(self, name: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM folders WHERE name = ?", (name,))

    def server_started(self, name: str) -> Optional[float]:
        """When the folder's server now running started, as Relay started it or took it over (Servers._begin): its
        chats start after this, so one that started before was an earlier server's. None when Relay can't tell."""
        started = self.db.setting(STARTED + name)
        return float(started) if isinstance(started, (int, float)) else None

    def set_server_started(self, name: str, started: Optional[float]) -> None:
        self.db.set_setting(STARTED + name, started)

    def own_server_runs(self, row: dict, tmux) -> bool:
        """Whether the server that ran a server's chat still runs, in its window of `tmux`: the server of the folder
        the chat ran in, unless that server started after the chat last did, as Sessions.revive tells them apart. A
        chat that started first was an earlier server's. When Relay can't tell when the server started, the folder's
        server running counts."""
        served = {Path(folder["path"]).resolve(): folder for folder in self.rows()}
        folder = folder_of(row.get("cwd"), list(served))
        if folder is None or not tmux.alive(server_window(served[folder])):
            return False
        started = self.server_started(served[folder]["name"])
        return started is None or (row.get("last_start") or 0) >= started

    def seed(self) -> list:
        """On the first run, serve the default folders that exist. Later runs add nothing, so a removed folder stays gone."""
        if self.db.setting("folders_seeded", False):
            return []
        added = []
        for name in DEFAULT_FOLDERS:
            folder = self.cfg.projects_root / name
            if folder.is_dir() and self.get(name) is None:
                self.add(str(folder))
                added.append(name)
        self.db.set_setting("folders_seeded", True)
        return added
