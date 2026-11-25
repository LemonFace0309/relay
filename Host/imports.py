"""Conversations Relay didn't start, brought in from the Claude home as parked sessions.

Every plan folder shares the one Claude home, so a conversation Claude Code recorded there, under any account or
in any app on the mini, is already on every plan's disk. A scan adds each one Relay doesn't know yet as a parked
session: listed with its folder and Claude Code's own title, with nothing running. Its history comes from the
record (Host.history), and your first message resumes it under the current plan.

A record still being written is left for a later scan, so a conversation that's just started elsewhere settles
first; a record with nothing you typed in it isn't a conversation to list.
"""
from __future__ import annotations

import logging
from pathlib import Path
import re
import time

from Host import history
from Host.config import HostConfig
from Host.db import HostDB, session_object, update_session
from Host.plans import Plans

log = logging.getLogger("relay.host")

CONVERSATION = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


class Importer:
    settle = 120.0   # seconds a record must go unchanged before it's listed

    def __init__(self, db: HostDB, cfg: HostConfig, plans: Plans):
        self.db = db
        self.cfg = cfg
        self.plans = plans
        self._empty: dict = {}   # records with nothing typed, by path, at the size and age they had
        self._seen: dict = {}    # listed records, by path, at the size and age last read

    def scan(self) -> list:
        """Add every settled conversation in the Claude home that isn't a session yet. Returns their IDs."""
        root = self.cfg.shared_home / "projects"
        if not root.is_dir():
            return []
        rows = self.db.rows("sessions")
        known = {row["id"] for row in rows} | {row.get("transcript") for row in rows if row.get("transcript")}
        added = []
        now = time.time()
        for row in rows:
            if row.get("imported") and row.get("history_until") is None and row.get("transcript"):
                self._follow(row, now)
        for path in sorted(root.glob("*/*.jsonl")):
            sid = path.stem
            if sid in known or str(path) in known or not CONVERSATION.match(sid):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if now - stat.st_mtime < self.settle or self._empty.get(path) == (stat.st_mtime_ns, stat.st_size):
                continue
            try:
                found = history.summary(path)
            except OSError as error:
                log.warning("import: couldn't read %s: %s", path, error)
                continue
            if not found.prompts:
                self._empty[path] = (stat.st_mtime_ns, stat.st_size)
                continue
            if self._add(sid, path, found, stat.st_mtime):
                self._seen[path] = (stat.st_mtime_ns, stat.st_size)
                added.append(sid)
        if added:
            log.info("import: listed %d conversation%s from the Claude home", len(added), "" if len(added) == 1 else "s")
        return added

    def _follow(self, row: dict, now: float) -> None:
        """A listed conversation Relay hasn't run yet may go on elsewhere: keep its title and last activity with
        its record once the record settles."""
        path = Path(row["transcript"])
        try:
            stat = path.stat()
        except OSError:
            return
        key = (stat.st_mtime_ns, stat.st_size)
        if self._seen.get(path) == key or now - stat.st_mtime < self.settle:
            return
        self._seen[path] = key
        try:
            found = history.summary(path)
        except OSError:
            return
        update_session(self.db, row["id"], title=found.title or row.get("title"),
                       updated=found.updated or row.get("updated"))

    def _add(self, sid: str, path: Path, found: history.Conversation, mtime: float) -> bool:
        with self.db.transaction():
            if self.db.get("sessions", sid) is not None:
                return False
            self.db.upsert("sessions", {
                "id": sid, "plan": self.plans.current(), "cwd": found.cwd, "title": found.title, "state": "parked",
                "created": found.started or mtime, "updated": found.updated or mtime, "transcript": str(path),
                "model": None, "permission_mode": None, "pid": None, "pid_start": None, "archived": 0,
                "imported": time.time(), "history_until": None})
            self.db.add_event(sid, "session.created", {"session": session_object(self.db.get("sessions", sid))})
        return True
