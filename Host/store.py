"""Relay Host's files outside its database, which the contract suite (Contracts/) uses too: each plan's folder linked to
the one Claude home (Store), JSON written whole and private (atomic_json), a plan's .claude.json changed under Claude
Code's own lock on it (user_config_lock), and the claude installed on this Mac (find_claude). Each refusal is a
HostError with the status the API answers it with."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time

from Host import HostError


def identifier(value: str) -> str:
    """A plan's ID, which names its folder: letters, digits, - and _, so it never reaches outside the store."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value):
        raise HostError("A plan ID is letters, digits, - and _, up to 80 characters.", 400)
    return value


def read_json(path: Path, default=None):
    """The JSON in the file, or `default` when there's no file. One that can't be read is left as it is."""
    try:
        with path.open() as stream:
            return json.load(stream)
    except FileNotFoundError:
        return default
    except (ValueError, OSError) as error:
        raise HostError("Couldn’t read %s. The file was kept intact." % path.name, 409) from error


def atomic_json(path: Path, value, before_replace=None) -> None:
    """Write the JSON whole, readable by this user only, through a file beside it that takes its place once it's on
    disk. `before_replace` runs just before that, and stops the write by raising."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def find_claude() -> str:
    """$RELAY_CLAUDE_BIN when it names an executable, else the claude installed on this Mac, its links resolved."""
    explicit = os.environ.get("RELAY_CLAUDE_BIN")
    paths = ([explicit] if explicit else []) + [str(Path.home() / ".local/bin/claude"),
                                                "/opt/homebrew/bin/claude", "/usr/local/bin/claude",
                                                shutil.which("claude")]
    for path in paths:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return str(Path(path).resolve())
    raise HostError("Install Claude Code first.", 500)


class Store:
    """The plan folders, one CLAUDE_CONFIG_DIR each, in <root>/profiles. Everything in one but its .claude.json links to
    the one Claude home (`default`), so a conversation written under one plan is already on every other's disk; the
    sign-in, which Claude Code keeps per folder, is never shared."""
    shared_directories = ("projects", "file-history", "tasks", "todos", "plans", "skills", "agents",
                          "rules", "commands", "plugins", "hooks", "output-styles", "shell-snapshots",
                          "agent-memory", "agent-memory-local")
    shared_files = ("history.jsonl", "CLAUDE.md", "settings.json", "keybindings.json", "mcp.json")

    def __init__(self, root: Path, default: Path):
        self.root = Path(root).expanduser().resolve()
        self.default = Path(default).expanduser().resolve()
        self.profiles = self.root / "profiles"

    def prepare_profile(self, plan_id: str) -> Path:
        """The plan's folder, its shared entries linked to the Claude home. Every link is checked before any is
        made: a folder that already holds an entry of its own is refused, and nothing of it is replaced."""
        path = self.profiles / identifier(plan_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in self.shared_directories + self.shared_files:
            link = path / name
            target = self.default / name
            if os.path.lexists(link):
                if not link.is_symlink() or link.resolve() != target.resolve():
                    raise HostError("The new profile already contains %s. No files were replaced." % name, 409)
        self.default.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in self.shared_directories + self.shared_files:
            target = self.default / name
            if name in self.shared_directories:
                target.mkdir(mode=0o700, exist_ok=True)
            elif name == "history.jsonl" and not target.exists():
                target.touch(mode=0o600)
            link = path / name
            if not os.path.lexists(link):
                link.symlink_to(target, target_is_directory=name in self.shared_directories)
        config = path / ".claude.json"
        if not config.exists():
            # Only portable settings to start with: an account's caches and identity never cross plans.
            source = read_json(self.default.parent / ".claude.json", {})
            portable = {k: source[k] for k in ("projects", "theme", "editorMode") if k in source}
            portable["hasCompletedOnboarding"] = True
            atomic_json(config, portable)
        return path

    def portable_conflicts(self, path: Path) -> list:
        """The shared entries of the plan's folder that don't link to the Claude home, for doctor."""
        conflicts = []
        for name in self.shared_directories + self.shared_files:
            link, target = Path(path) / name, self.default / name
            if os.path.lexists(link) and (not link.is_symlink() or link.resolve() != target.resolve()):
                conflicts.append(name)
            elif name in self.shared_directories and target.exists() and not target.is_dir():
                conflicts.append(name)
        return conflicts


def read_object(path: Path) -> tuple:
    """A config file's JSON object and its bytes as read, to tell later whether it changed: ({}, None) when there's
    no file. One that isn't a JSON object is left as it is."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, None
    if not raw:
        return {}, raw
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError()
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, UnicodeError) as error:
        raise HostError("Claude’s user configuration needs review. Its original file was kept intact.", 409) from error
    return value, raw


@contextmanager
def user_config_lock(path: Path, timeout: float = 8.0):
    """Claude Code's own lock on a config file, as 2.1.319 takes it: a .lock folder beside the file, made to take it,
    removed to give it back, stale once 10 seconds old and kept fresh every 5 seconds while held. Relay never goes on
    without it. Yields a check that refuses once the lock is no longer Relay's, to make before each write."""
    lock = Path(str(path) + ".lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            lock.mkdir(mode=0o700)
            break
        except FileExistsError:
            try:
                before = lock.lstat()
                if not stat.S_ISDIR(before.st_mode) or before.st_uid != os.getuid():
                    raise HostError("Claude’s configuration lock needs review. No settings were changed.", 409)
                # Claude Code's own stale threshold. Never a symlink, a folder with something in it, or a lock whose
                # identity or time changed meanwhile.
                if before.st_mtime < time.time() - 10:
                    after = lock.lstat()
                    if (before.st_dev, before.st_ino, before.st_mtime_ns) == (after.st_dev, after.st_ino,
                                                                             after.st_mtime_ns):
                        lock.rmdir()
                        continue
            except FileNotFoundError:
                continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise HostError("Claude is saving its configuration. Try again in a moment.", 409)
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    descriptor = os.open(str(lock), os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    acquired = os.fstat(descriptor)
    stopped, compromised = threading.Event(), threading.Event()

    def owned():
        try:
            current = lock.lstat()
            return (current.st_dev, current.st_ino) == (acquired.st_dev, acquired.st_ino)
        except OSError:
            return False

    def verify():
        if compromised.is_set() or not owned():
            raise HostError("Claude’s configuration lock changed. No further settings were written.", 409)

    def heartbeat():
        while not stopped.wait(5):
            try:
                if not owned():
                    compromised.set()
                    return
                os.utime(descriptor, None)
            except OSError:
                compromised.set()
                return
    worker = threading.Thread(target=heartbeat, name="Relay config heartbeat", daemon=True)
    worker.start()
    try:
        verify()
        yield verify
    finally:
        stopped.set()
        worker.join(timeout=1)
        try:
            if owned():
                lock.rmdir()
        finally:
            os.close(descriptor)
