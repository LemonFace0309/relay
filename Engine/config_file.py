"""Narrow user-config edits using Claude Code 2.1.319's mkdir lock protocol.

The CLI's MCP remove command clears provider OAuth state. Configuration-only
edits instead share its .lock directory (10s stale / 5s heartbeat), reread under
that lock, and preserve every unrelated key and every provider credential store.
"""
from __future__ import annotations
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import threading
import time
import uuid

from storage import RelayError, atomic_json


def read_object(path):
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
        raise RelayError('Claude’s user configuration needs review. Its original file was kept intact.') from error
    return value, raw


@contextmanager
def user_config_lock(path, timeout=8.0):
    """Cooperate with the vendor lock; never proceed without owning it."""
    lock = Path(str(path) + '.lock')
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
                    raise RelayError('Claude’s configuration lock needs review. No settings were changed.')
                # Match the vendor's stale threshold. Never remove a symlink,
                # populated directory, or a lock whose identity/mtime changed.
                if before.st_mtime < time.time() - 10:
                    after = lock.lstat()
                    if (before.st_dev, before.st_ino, before.st_mtime_ns) == (after.st_dev, after.st_ino, after.st_mtime_ns):
                        lock.rmdir()
                        continue
            except FileNotFoundError:
                continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise RelayError('Claude is saving its configuration. Try Sync again in a moment.', retryable=True)
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    descriptor = os.open(str(lock), os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0))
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
            raise RelayError('Claude’s configuration lock changed. No further settings were written.', retryable=True)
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
    worker = threading.Thread(target=heartbeat, name='Relay config heartbeat', daemon=True)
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


UNSET = object()


def update_mcp_entry(store, path, account_id, name, definition, expected=UNSET):
    with user_config_lock(path) as verify:
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise RelayError('Claude’s user configuration changed location. No settings were changed.')
        config, original = read_object(path)
        servers = config.get('mcpServers', {})
        if not isinstance(servers, dict):
            raise RelayError('Claude’s tool configuration needs review. Its original file was kept intact.')
        current = servers.get(name)
        if expected is not UNSET and current != expected:
            raise RelayError('Claude’s tool settings changed during Sync. Its latest configuration was kept.', retryable=True)
        if current == definition:
            return
        # This backup is the actual fresh native state, not an earlier snapshot.
        backup = store.root / 'tools' / 'backups' / account_id / (uuid.uuid4().hex + '.json')
        atomic_json(backup, config)
        if definition is None:
            servers.pop(name, None)
        else:
            servers[name] = definition
        config['mcpServers'] = servers
        def before_replace():
            verify()
            _, latest = read_object(path)
            if latest != original:
                raise RelayError('Claude saved new settings during Sync. Its latest configuration was kept.', retryable=True)
        # The rename and fsync are local and bounded; native writers share the
        # lock through this operation. No credential cache API is ever called.
        atomic_json(path, config, before_replace=before_replace)
