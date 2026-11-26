"""Conversations Relay didn't start, brought in from the Claude home as parked sessions.

Every plan folder shares the one Claude home, so a conversation Claude Code recorded there, under any account or
in any app on the mini, is already on every plan's disk. A scan adds each one Relay doesn't know yet as a parked
session: listed with its folder and Claude Code's own title, with nothing running. Its history comes from the
record (Host.history), and your first message resumes it under the current plan.

A record still being written is left for a later scan, so a conversation that's just started elsewhere settles
first; a record with nothing you typed in it isn't a conversation to list, and nor is one of the release test's
(Host.release_check), in the check folder, which a restart can cut short before the check deletes it.

Where the Claude app keeps a record of its own for a conversation (Host.claude_app), what it says wins: Relay shows
the app's name for it, knows the scheduled task it ran for and the project a worktree came from, and leaves out
what you archived there. Each scan brings a rename or an archive in the app across.
"""
from __future__ import annotations

import logging
from pathlib import Path
import re
import time
from typing import Optional

from Host import history
from Host.claude_app import AppSession, AppSessions
from Host.config import HostConfig
from Host.db import HostDB, session_object, update_session
from Host.plans import Plans

log = logging.getLogger("relay.host")

CONVERSATION = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


class Importer:
    settle = 120.0   # seconds a record must go unchanged before it's listed

    def __init__(self, db: HostDB, cfg: HostConfig, plans: Plans, app: Optional[AppSessions] = None):
        self.db = db
        self.cfg = cfg
        self.plans = plans
        self.app = app if app is not None else AppSessions(cfg.claude_app)
        # Records not to list, nothing typed in them or the release test's, by path, at the size and age they had.
        self._empty: dict = {}
        self._seen: dict = {}    # listed records, by path, at the size and age last read

    def scan(self) -> list:
        """Add every settled conversation in the Claude home that isn't a session yet, and keep the listed ones with
        what their records and the Claude app say. Returns the IDs added."""
        apps = self.app.read()
        rows = self.db.rows("sessions")
        now = time.time()
        for row in rows:
            fields = self._follow(row, now) if row.get("imported") and row.get("history_until") is None \
                and row.get("transcript") else {}
            fields.update(_from_app(apps.get(row["id"])))
            if any(row.get(name) != value for name, value in fields.items()):
                update_session(self.db, row["id"], **fields)
        root = self.cfg.shared_home / "projects"
        if not root.is_dir():
            return []
        known = {row["id"] for row in rows} | {row.get("transcript") for row in rows if row.get("transcript")}
        added = []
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
            if not found.prompts or self._checking(found):
                self._empty[path] = (stat.st_mtime_ns, stat.st_size)
                continue
            if self._add(sid, path, found, stat.st_mtime, apps.get(sid)):
                self._seen[path] = (stat.st_mtime_ns, stat.st_size)
                added.append(sid)
        if added:
            log.info("import: listed %d conversation%s from the Claude home", len(added), "" if len(added) == 1 else "s")
        return added

    def _checking(self, found: history.Conversation) -> bool:
        """Whether the conversation is one of the release test's, run in the check folder: never Relay's to list."""
        return bool(found.cwd) and Path(found.cwd).resolve() == self.cfg.check_root.resolve()

    def _follow(self, row: dict, now: float) -> dict:
        """A listed conversation Relay hasn't run yet may go on elsewhere: its title and last activity, once its
        record has changed and settled again."""
        path = Path(row["transcript"])
        try:
            stat = path.stat()
        except OSError:
            return {}
        key = (stat.st_mtime_ns, stat.st_size)
        if self._seen.get(path) == key or now - stat.st_mtime < self.settle:
            return {}
        self._seen[path] = key
        try:
            found = history.summary(path)
        except OSError:
            return {}
        return {"title": found.title or row.get("title"), "updated": found.updated or row.get("updated")}

    def _add(self, sid: str, path: Path, found: history.Conversation, mtime: float,
             app: Optional[AppSession]) -> bool:
        with self.db.transaction():
            if self.db.get("sessions", sid) is not None:
                return False
            self.db.upsert("sessions", {
                "id": sid, "plan": self.plans.current(), "cwd": found.cwd, "title": found.title, "state": "parked",
                "created": found.started or mtime, "updated": found.updated or mtime, "transcript": str(path),
                "model": None, "permission_mode": None, "pid": None, "pid_start": None, "archived": 0,
                "imported": time.time(), "history_until": None, "task": found.task_id, "origin": None,
                **_from_app(app)})
            self.db.add_event(sid, "session.created", {"session": session_object(self.db.get("sessions", sid))})
        return True


def _from_app(app: Optional[AppSession]) -> dict:
    """What the Claude app says about a conversation, as session fields: its name once it has one, the scheduled
    task it ran for, the project a worktree came from, and whether it's archived."""
    if app is None:
        return {}
    fields = {"archived": 1 if app.archived else 0}
    for name, value in (("title", app.title), ("task", app.task), ("origin", app.origin)):
        if value:
            fields[name] = value
    return fields
