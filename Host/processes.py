"""The mini's programs, as ps and lsof list them. Every listing runs in the LaunchAgent's own locale, en_US.UTF-8, so
its columns read the same whatever the Mac's language (in Japanese, a start time is four words, not five), and its
arguments and folders read as they are (the C locale escapes é as M-CM-)). A listing that fails, hangs or is cut short
raises Unlisted rather than reading as no programs at all. A caller that can't tell acts as if what it looks for
might still run."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
from typing import NamedTuple, Optional

TIMEOUT = 10
LOCALE = "en_US.UTF-8"


class Unlisted(RuntimeError):
    """ps or lsof couldn't list the mini's programs."""


class Process(NamedTuple):
    pid: int
    parent: int
    started: str  # as ps prints it: Thu Nov 26 22:57:01 2026
    args: str


def _run(*argv: str) -> subprocess.CompletedProcess:
    """The tool's answer, however it exited. One that couldn't run, ran past TIMEOUT or was ended by a signal is
    Unlisted: it said nothing that can be trusted."""
    try:
        result = subprocess.run(list(argv), capture_output=True, encoding="utf-8", errors="replace",
                                timeout=TIMEOUT, env=dict(os.environ, LC_ALL=LOCALE))
    except (OSError, subprocess.SubprocessError) as error:
        raise Unlisted(f"{' '.join(argv)}: {error}") from error
    if result.returncode < 0:
        raise Unlisted(f"{' '.join(argv)}: ended by signal {-result.returncode}")
    return result


def _ps(*args: str, whole: bool = False) -> str:
    """ps's output. A query for a pid that no process has prints nothing and exits 1 with nothing on stderr; a
    failure says why on stderr. A listing of every program (`whole`) counts only when ps exits 0: one that stopped
    partway would leave programs out."""
    result = _run("ps", *args)
    if result.returncode != 0 and (whole or result.stderr.strip()):
        raise Unlisted(f"ps {' '.join(args)} exited {result.returncode}: {result.stderr.strip()[:300]}")
    return result.stdout


def listing() -> list:
    """Every process on the mini."""
    found = []
    for line in _ps("-axo", "pid=,ppid=,lstart=,args=", whole=True).splitlines():
        parts = line.split(None, 7)  # the pid, its parent's, five words of start time, then the arguments
        if len(parts) >= 7 and parts[0].isdigit() and parts[1].isdigit():
            args = parts[7] if len(parts) > 7 else ""
            found.append(Process(int(parts[0]), int(parts[1]), " ".join(parts[2:7]), args))
    if not found:
        raise Unlisted("ps listed no programs, not even itself")
    return found


def _none_has(pid: int) -> None:
    """ps printed nothing for the pid, as it does for one no process has, and as a ps that fails silently can: the
    kernel says which. Unlisted when a process does have it, its owner's or anyone else's."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return
    except PermissionError:
        pass
    raise Unlisted(f"ps printed nothing for pid {pid}, but a process has it")


def gone(pid: int) -> bool:
    """Whether the kernel says no process has the pid, which a stop's wait asks before ps: one that has it, another
    user's included, may still be the program waited for, which only its start time tells (started)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def started(pid: int) -> Optional[str]:
    """When the process started, as ps prints it, or None when no process has that pid."""
    found = " ".join(_ps("-o", "lstart=", "-p", str(int(pid))).split())
    if not found:
        _none_has(int(pid))
    return found or None


def elapsed(pid: int) -> Optional[float]:
    """How long the process has run, in seconds, or None when no process has that pid."""
    ran = _ps("-o", "etime=", "-p", str(int(pid))).strip()  # [dd-][hh:]mm:ss
    if not ran:
        _none_has(int(pid))
        return None
    days, _, clock = ran.rpartition("-")
    parts = clock.split(":")
    if not all(part.isdigit() for part in parts) or (days and not days.isdigit()):
        raise Unlisted(f"ps gave a running time Relay can't read: {ran}")
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return float(seconds + int(days or 0) * 86400)


def cwd(pid: int) -> Optional[Path]:
    """The process's working folder, or None when no process has that pid: lsof then lists nothing and says nothing.
    Unlisted when lsof can't say, so a folder never reads as another one for want of an answer."""
    result = _run("lsof", "-a", "-p", str(int(pid)), "-d", "cwd", "-Fn")
    names = [line[1:] for line in result.stdout.splitlines() if line.startswith("n")]
    if names:
        return Path(names[0]).resolve()
    if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
        return None
    raise Unlisted(f"lsof found no working folder for {pid} (exit {result.returncode}): "
                   f"{result.stderr.strip()[:300]}")


def command(pid: int) -> str:
    """The process's command line, for a log, or nothing when it can't be had."""
    try:
        return _ps("-o", "args=", "-p", str(int(pid))).strip()
    except Unlisted:
        return ""


def same_start(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two start times ps printed are the same moment: it pads a day of the month with a space."""
    return bool(a and b) and a.split() == b.split()
