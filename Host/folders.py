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
DEFAULT_FOLDERS = ("pathlete", "humanpost", "gleam", "claude-editing", "relay")
PREFIX = "rc-"  # every window named so is a server


def window_name(name: str, path: str) -> str:
    """The window for a folder's server: rc-, the folder's name in plain lowercase letters, digits and dashes, and a
    short hash of its path, as in rc-c-sharp-3f9a1b. tmux reads formats in a window's name (C#Sharp would read as
    Crelayharp), and two folders of one name at two paths never share a window. A folder added by a host from before
    this keeps rc-<name>, the window its server already runs in (HostDB's ADDED_COLUMNS)."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:24].strip("-") or "folder"
    return f"{PREFIX}{slug}-{hashlib.sha256(path.encode('utf-8')).hexdigest()[:6]}"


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
