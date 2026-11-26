"""The mini's programs, as ps lists them. Every listing runs in the C locale, so its columns read the same whatever
the Mac's language (in Japanese, a start time is four words, not five), and a listing that fails raises Unlisted
rather than reading as no programs at all. A caller that can't tell acts as if what it looks for might still run."""
from __future__ import annotations

import os
import subprocess
from typing import NamedTuple, Optional

TIMEOUT = 10


class Unlisted(RuntimeError):
    """ps couldn't list the mini's programs."""


class Process(NamedTuple):
    pid: int
    parent: int
    started: str  # as ps prints it in the C locale: Thu Nov 26 22:57:01 2026
    args: str


def _ps(*args: str) -> str:
    """ps's output. A query for a pid that no process has prints nothing and exits 1 with nothing on stderr; a
    failure says why on stderr."""
    try:
        result = subprocess.run(["ps", *args], capture_output=True, text=True, timeout=TIMEOUT,
                                env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError) as error:
        raise Unlisted(f"ps {' '.join(args)}: {error}") from error
    if result.returncode != 0 and result.stderr.strip():
        raise Unlisted(f"ps {' '.join(args)}: {result.stderr.strip()[:300]}")
    return result.stdout


def listing() -> list:
    """Every process on the mini."""
    found = []
    for line in _ps("-axo", "pid=,ppid=,lstart=,args=").splitlines():
        parts = line.split(None, 7)  # the pid, its parent's, five words of start time, then the arguments
        if len(parts) >= 7 and parts[0].isdigit() and parts[1].isdigit():
            args = parts[7] if len(parts) > 7 else ""
            found.append(Process(int(parts[0]), int(parts[1]), " ".join(parts[2:7]), args))
    if not found:
        raise Unlisted("ps listed no programs, not even itself")
    return found


def started(pid: int) -> Optional[str]:
    """When the process started, as ps prints it, or None when no process has that pid."""
    return " ".join(_ps("-o", "lstart=", "-p", str(int(pid))).split()) or None


def elapsed(pid: int) -> Optional[float]:
    """How long the process has run, in seconds, or None when no process has that pid."""
    ran = _ps("-o", "etime=", "-p", str(int(pid))).strip()  # [dd-][hh:]mm:ss
    if not ran:
        return None
    days, _, clock = ran.rpartition("-")
    parts = clock.split(":")
    if not all(part.isdigit() for part in parts) or (days and not days.isdigit()):
        raise Unlisted(f"ps gave a running time Relay can't read: {ran}")
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return float(seconds + int(days or 0) * 86400)


def command(pid: int) -> str:
    """The process's command line, for a log, or nothing when it can't be had."""
    try:
        return _ps("-o", "args=", "-p", str(int(pid))).strip()
    except Unlisted:
        return ""


def same_start(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two start times ps printed are the same moment: it pads a day of the month with a space."""
    return bool(a and b) and a.split() == b.split()
