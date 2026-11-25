"""What the Claude app on the mini says about each conversation it runs, and which folder a session belongs to.

The app keeps a record of every conversation, under claude-code-sessions/<account>/<org>/local_<id>.json. Relay
lists those same conversations (Host.imports), so it takes from each record what the app's sidebar shows: the
title, whether you archived it, the scheduled task it ran for, and the folder a worktree was made from. Relay only
reads these files. A record it can't read is left out, and its conversation keeps what Claude Code's own record
says.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
from typing import Optional

log = logging.getLogger("relay.host")

# Claude Code makes worktrees in the project's own .claude/worktrees; the app's sessions with no folder picked run
# in scratch folders of its own.
WORKTREE = re.compile(r"\A(.+?)/\.claude/worktrees/[^/]+(?:/|\Z)")
SCRATCH = re.compile(r"/scratch-workspaces/[^/]+/[^/]+/scratch-\d{4}-\d{2}-\d{2}-[0-9a-f]{6}(?:/|\Z)")


def folder_name(cwd: Optional[str], origin: Optional[str] = None) -> Optional[str]:
    """The folder a session belongs to, as Claude's sidebar groups it: a worktree belongs to the project it was made
    from, and a session in one of the app's scratch folders belongs to none."""
    if origin:
        return os.path.basename(origin.rstrip("/")) or None
    cwd = (cwd or "").rstrip("/")
    if not cwd or SCRATCH.search(cwd):
        return None
    worktree = WORKTREE.match(cwd)
    return os.path.basename(worktree.group(1) if worktree else cwd) or None


@dataclass(frozen=True)
class AppSession:
    title: Optional[str]    # the app's name for it, once it has one
    archived: bool
    task: Optional[str]     # the scheduled task it ran for, by the task's ID
    origin: Optional[str]   # for a worktree, the folder it was made from


class AppSessions:
    """The app's records, by the Claude Code session each one runs. A record is parsed again only once it changes."""

    def __init__(self, root: Path):
        self.root = Path(root) / "claude-code-sessions"
        self._read: dict = {}   # path -> ((mtime_ns, size), session ID or None, AppSession or None)

    def read(self) -> dict:
        found, seen = {}, {}
        for path in self.root.glob("*/*/local_*.json"):
            try:
                stat = path.stat()
            except OSError:
                continue
            key = (stat.st_mtime_ns, stat.st_size)
            cached = self._read.get(path)
            seen[path] = cached if cached and cached[0] == key else (key, *_parse(path))
            sid, session = seen[path][1], seen[path][2]
            if sid and sid not in found:
                found[sid] = session
        self._read = seen
        return found


def _parse(path: Path) -> tuple:
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError) as error:
        log.debug("claude app: couldn't read %s: %s", path, error)
        return None, None
    if not isinstance(record, dict) or not isinstance(record.get("cliSessionId"), str) or not record["cliSessionId"]:
        return None, None
    title = record.get("title")
    task = record.get("scheduledTaskId")
    origin, cwd = record.get("originCwd"), record.get("cwd")
    return record["cliSessionId"], AppSession(
        title=title.strip() if isinstance(title, str) and title.strip() else None,
        archived=record.get("isArchived") is True,
        task=task if isinstance(task, str) and task else None,
        origin=origin if isinstance(origin, str) and origin and origin != cwd else None)
