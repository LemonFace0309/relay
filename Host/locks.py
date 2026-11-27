"""Relay Host's locks: an exclusive flock on a file of its own, across threads and processes (take, file_lock), and the
host lock every process-management step takes (exclusive)."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import threading
from typing import Iterator, Optional

from Host.config import HostConfig


def take(path: Path, blocking: bool = True) -> Optional[int]:
    """An exclusive flock on the file at `path`, made (0600) if it isn't there: the open file that holds it, which
    drops the lock when closed, or None without blocking while another holds it."""
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def file_lock(path: Path, blocking: bool = True) -> Iterator[bool]:
    """The lock on the file at `path` (take) while the block runs: True once it's held; without blocking, False while
    another holds it."""
    fd = take(path, blocking)
    try:
        yield fd is not None
    finally:
        if fd is not None:
            os.close(fd)  # closing drops the lock


class _HostLock:
    """One process-management step at a time, across this process's threads (an RLock) and across processes (flock
    on host/sessions.lock): creating, resuming, stopping and delivering, and a transfer from start to finish."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.rlock = threading.RLock()
        self.depth = 0
        self.fd = None

    def acquire(self, blocking: bool = True) -> bool:
        if not self.rlock.acquire(blocking):
            return False
        if self.depth == 0:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = take(self.path, blocking)
            if fd is None:
                self.rlock.release()
                return False
            self.fd = fd
        self.depth += 1
        return True

    def release(self) -> None:
        self.depth -= 1
        if self.depth == 0:
            os.close(self.fd)  # closing drops the flock
            self.fd = None
        self.rlock.release()


_locks = {}
_locks_guard = threading.Lock()


@contextmanager
def exclusive(cfg: HostConfig, blocking: bool = True) -> Iterator[bool]:
    with _locks_guard:
        lock = _locks.setdefault(str(cfg.lock_path), _HostLock(cfg.lock_path))
    if not lock.acquire(blocking):
        yield False
        return
    try:
        yield True
    finally:
        lock.release()
