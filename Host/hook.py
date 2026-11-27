"""Relay Host's hook and status line. Claude Code runs Relay's own copy of this file, in the host's folder
(Host.overlay.write_hook), for every hook event and status line update, through a shell:

    /usr/bin/python3 -I <host root>/hook.py hook|statusline --root <host root>; exit 0

It appends each event to spool/<session>.jsonl and returns at once, saying nothing, so it works the same whether the
daemon is up or down: the spool is a plain append, which the daemon reads when it next runs. It never holds a prompt,
question or approval: in a Remote Control chat Claude's own apps answer those. An earlier Relay passed --hold for the
approvals it held for a screen to answer; a program that still runs that Relay's hooks passes it yet, and it's taken
for nothing.

Standard library only. Any failure is logged and the hook still exits 0, so it can never break a session.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import sys
import time
import traceback

# What the daemon reads from a status line update; the rest (workspace, prompt cache, ...) isn't kept.
STATUSLINE_KEYS = ("session_id", "session_name", "transcript_path", "cwd", "model", "rate_limits", "version",
                   "cost", "context_window", "effort")


def safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in str(name))[:200] or "unknown"


def append(root: Path, session: str, record: dict) -> None:
    """One line on the session's spool. Hooks run in parallel, so each line is written whole under a lock."""
    spool = Path(root) / "spool"
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(spool / f"{safe(session)}.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
    finally:
        os.close(fd)  # closing releases the lock


def statusline_text(data: dict) -> str:
    """<model> · 5h <n>% · 7d <n>%, leaving out a window Claude Code didn't report."""
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    parts = [str(model.get("display_name") or model.get("id") or "Claude")]
    limits = data.get("rate_limits") if isinstance(data.get("rate_limits"), dict) else {}
    for key, name in (("five_hour", "5h"), ("seven_day", "7d")):
        window = limits.get(key)
        used = window.get("used_percentage") if isinstance(window, dict) else None
        if isinstance(used, (int, float)) and not isinstance(used, bool):
            parts.append(f"{name} {used:.0f}%")
    return " · ".join(parts)


def parse(argv: list):
    mode = argv[0] if argv else None
    if mode not in ("hook", "statusline"):
        raise ValueError(f"unknown mode {mode!r}")
    return mode, Path(argv[argv.index("--root") + 1])


def _log_error(root, mode: str) -> None:
    try:
        text = f"[{time.time()}] {mode}\n{traceback.format_exc()}\n"
        if root is None:
            sys.stderr.write(text)
            return
        Path(root).mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(Path(root) / "hook-errors.log", "a") as stream:
            stream.write(text)
    except Exception:
        pass


def main(argv: list, stdin=sys.stdin, stdout=sys.stdout, environ=os.environ, now=time.time) -> int:
    mode, root = "unknown", None
    try:
        mode, root = parse(argv)
        text = stdin.read()
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {"raw": text}
        t = now()
        relay = environ.get("RELAY_SESSION") or None
        session = relay or data.get("session_id") or "unknown"
        base = {"config": environ.get("CLAUDE_CONFIG_DIR") or None, "relay": relay}
        if mode == "statusline":
            kept = {k: data[k] for k in STATUSLINE_KEYS if k in data}
            append(root, session, {"t": t, "event": "statusline", "data": kept, **base})
            stdout.write(statusline_text(data) + "\n")
            stdout.flush()
            return 0
        append(root, session, {"t": t, "event": data.get("hook_event_name") or "unknown", "data": data, **base})
    except Exception:
        _log_error(root, mode)
        if mode == "statusline":
            try:
                stdout.write("Relay\n")
                stdout.flush()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
