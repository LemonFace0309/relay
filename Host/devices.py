"""The screens Relay Host's API serves, each known by a token that only the screen holds: the host keeps its SHA-256.

A Mac elsewhere pairs once, with `python3 -m Host pair <name>`. A screen on the mini itself needs no pairing: the host
keeps a device for it, "This Mac", whose token it writes to <host>/local-token for a client there to read and send to
http://127.0.0.1:7788. Only Charles's user can read the file, and the token is never logged or sent in a response.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import tempfile
import time

from Host.config import HostConfig
from Host.db import HostDB

log = logging.getLogger("relay.host")

LOCAL_ID = "local"
LOCAL_NAME = "This Mac"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _private(path) -> bool:
    """Make the file readable and writable by this user only. False when it can't be."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        return False
    return True


def ensure_local(db: HostDB, cfg: HostConfig) -> None:
    """Make sure a screen on the mini can connect, as the host starts. While the file holds the device's token, both
    stay as they are, so an app running there keeps its token across restarts, and the file is made readable by this
    user only again, as one restored from a backup may not be. Without the file, the device or a token that matches,
    or with a file this user can't make private, a new token replaces the old one, which stops working."""
    path = cfg.local_token
    try:
        token = path.read_text().strip()
    except OSError:  # not there, or not readable: either way no screen can use it
        token = ""
    row = db.get("devices", LOCAL_ID)
    if token and row is not None and row.get("token_hash") == token_hash(token) and _private(path):
        return
    token = secrets.token_urlsafe(32)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name, dir=str(path.parent))  # 0600, whatever the umask
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(token)
            stream.flush()
            os.fsync(stream.fileno())
        db.upsert("devices", {"id": LOCAL_ID, "name": LOCAL_NAME, "token_hash": token_hash(token),
                              "created": time.time(), "last_seen": None})
        os.replace(temporary, path)  # all at once: a client never reads half a token
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    log.info("made a new token for a screen on this Mac, in %s", path)
