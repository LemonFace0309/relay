"""Whether a Claude Code engine still has work that stopping it would kill.

Claude Code's status file says "idle" between turns even while background
commands it started are still running, and its desktop UI may not label them.
These checks look at the engine itself:

- every Bash tool call runs as a shell sourced from ~/.claude/shell-snapshots/,
  so such a shell under the engine is a running command;
- a running task writes to its file in the conversation's task folder, so an
  open file there is running work, even if its process was reparented;
- an in-process background agent's task file links to its transcript, which it
  writes as it works, so one written in the last five minutes counts as activity.
  (A foreground Bash call's file is deleted when the call ends.)
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time
import uuid

SNAPSHOT_MARKER = "/shell-snapshots/"
AGENT_RECENT_SECONDS = 300


def _default_task_root():
    return Path("/private/tmp") / ("claude-%d" % os.getuid())


def _process_table():
    output = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="], capture_output=True,
                            text=True, timeout=5, env=dict(os.environ, LC_ALL="C")).stdout
    table = []
    for line in output.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table.append((int(parts[0]), int(parts[1]), parts[2] if len(parts) == 3 else ""))
    return table


def _running_commands(pid, table):
    children = {}
    for child, parent, command in table:
        children.setdefault(parent, []).append((child, command))
    count, stack, seen = 0, [pid], {pid}
    while stack:
        for child, command in children.get(stack.pop(), []):
            if child in seen:
                continue
            seen.add(child)
            if SNAPSHOT_MARKER in command:
                count += 1  # One Bash tool call; whatever it spawned is part of it.
            else:
                stack.append(child)
    return count


def _open_files(folder):
    result = subprocess.run(["/usr/sbin/lsof", "-F", "n", "+D", str(folder)], capture_output=True,
                            text=True, timeout=10)
    return {line[1:] for line in result.stdout.splitlines() if line.startswith("n")}


def _valid_session(session_id):
    try:
        return str(uuid.UUID(str(session_id))) == str(session_id).lower()
    except ValueError:
        return False


def running_work(pid, session_id, *, now=None, process_table=None, task_root=None, tasks=True):
    """Counts of work stopping this engine would kill.

    With tasks=False only the engine's own processes count: the task folder belongs
    to the conversation, so another account's copy must not report it as its own.
    """
    now = time.time() if now is None else now
    table = _process_table() if process_table is None else process_table
    report = {"commands": _running_commands(pid, table), "openTasks": 0, "recentTasks": 0, "uncheckedTasks": 0}
    if not tasks or not _valid_session(session_id):
        return report
    root = _default_task_root() if task_root is None else Path(task_root)
    for folder in root.glob("*/%s/tasks" % session_id):
        if not folder.is_dir():
            continue
        try:
            held = _open_files(folder)
        except subprocess.TimeoutExpired:
            report["uncheckedTasks"] += 1
            continue
        for path in folder.iterdir():
            try:
                if str(path) in held or str(path.resolve()) in held:
                    report["openTasks"] += 1
                elif path.is_symlink():
                    # A background agent's task file links to its transcript, which it writes as it works.
                    if now - path.stat().st_mtime < AGENT_RECENT_SECONDS:
                        report["recentTasks"] += 1
            except (FileNotFoundError, NotADirectoryError):
                continue  # Claude removes a finished call's file; a link can outlive its transcript.
    return report


def describe_work(report):
    commands, open_tasks, recent, unchecked = (report.get(key, 0) for key in
                                               ("commands", "openTasks", "recentTasks", "uncheckedTasks"))
    if commands:
        return ("a command" if commands == 1 else "%d commands" % commands) + " running in the background"
    if open_tasks:
        return "a background task running" if open_tasks == 1 else "%d background tasks running" % open_tasks
    if unchecked:
        return "background tasks Relay couldn’t check"
    if recent:
        return "a background agent that was working in the last 5 minutes"
    return None
