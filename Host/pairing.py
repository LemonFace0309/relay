"""Pairing another Mac with one link, and the screens paired so far.

A Mac where Relay Host runs makes a pairing link for another Mac (POST /v1/pairings, or `python3 -m Host pair --link`):
relay://pair?host=<its address>&code=<a one-time code>&name=<its name>. Relay for Mac on the other Mac sends the code
to POST /v1/pair, the one route that needs no token, and gets a device token of its own in exchange. A code works once,
for PAIRING_SECONDS, and the host keeps only its SHA-256, as it keeps a token's: a link left in a chat or a clipboard
is worth nothing once it's been used or has run out. The address is the API as Tailscale publishes it on the tailnet
(Host.access), so a link reaches nothing on the public internet.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import time
from typing import Optional
from urllib.parse import quote, urlencode
import uuid

from Host import HostError
from Host.db import HostDB
from Host.devices import LOCAL_ID

log = logging.getLogger("relay.host")

PAIRING_SECONDS = 15 * 60.0
MAX_OPEN = 20        # links not yet used: a screen that makes more drops the oldest
SCHEME = "relay"
NAME_LIMIT = 60


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def device_name(value) -> str:
    """A device's name as the host keeps it: trimmed, 1 to 60 characters, no control characters."""
    if not isinstance(value, str):
        raise HostError("The request needs device as text.", 400)
    name = " ".join(value.split())
    if not name or len(name) > NAME_LIMIT or any(ord(c) < 32 for c in name):
        raise HostError(f"A device's name is 1 to {NAME_LIMIT} characters.", 400)
    return name


def link(address: str, code: str, host_name: Optional[str]) -> str:
    """relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net&code=…&name=Mac%20mini, every part percent-encoded,
    spaces as %20: Foundation's URLComponents reads a + as itself."""
    query = {"host": address, "code": code}
    if host_name:
        query["name"] = host_name
    return f"{SCHEME}://pair?{urlencode(query, quote_via=quote)}"


class Pairings:
    def __init__(self, db: HostDB):
        self.db = db

    def create(self, address: Optional[str], host_name: Optional[str], now: Optional[float] = None) -> dict:
        """A one-time code, and the link that carries it with the host's address and name. With no address, as before
        Tailscale publishes the API, there's no link: the code alone, for a screen that knows the address."""
        now = time.time() if now is None else now
        code = secrets.token_urlsafe(24)
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM pairings WHERE expires <= ?", (now,))
            conn.execute("DELETE FROM pairings WHERE code_hash NOT IN (SELECT code_hash FROM pairings "
                         "ORDER BY created DESC LIMIT ?)", (MAX_OPEN - 1,))
            conn.execute("INSERT INTO pairings(code_hash, created, expires) VALUES (?, ?, ?)",
                         (code_hash(code), now, now + PAIRING_SECONDS))
        return {"code": code, "expiresAt": now + PAIRING_SECONDS,
                "link": link(address, code, host_name) if address else None, "address": address}

    def redeem(self, code, device, now: Optional[float] = None) -> dict:
        """Exchange a code for a device token, once: the code goes as the device is made, in one write. 401 for a code
        this host never made or that's been used, 410 for one that ran out."""
        now = time.time() if now is None else now
        if not isinstance(code, str) or not code.strip():
            raise HostError("The request needs code as text.", 400)
        name = device_name(device)
        token = secrets.token_urlsafe(32)
        device_id = str(uuid.uuid4())
        with self.db.transaction() as conn:
            row = conn.execute("SELECT expires FROM pairings WHERE code_hash = ?",
                               (code_hash(code.strip()),)).fetchone()
            if row is None:
                raise HostError("This pairing link has been used, or it's for another Mac. Make a new one in Relay "
                                "on the Mac you're pairing with.", 401)
            conn.execute("DELETE FROM pairings WHERE code_hash = ?", (code_hash(code.strip()),))
            if row["expires"] <= now:
                raise HostError("This pairing link has run out: each works for 15 minutes. Make a new one in Relay "
                                "on the Mac you're pairing with.", 410)
            conn.execute("INSERT INTO devices(id, name, token_hash, created, last_seen) VALUES (?, ?, ?, ?, ?)",
                         (device_id, name, hashlib.sha256(token.encode()).hexdigest(), now, now))
        log.info("paired %s with a pairing link", name)
        return {"token": token, "device": {"id": device_id, "name": name}}

    def devices(self) -> list:
        """The screens paired with this host, oldest first: this Mac's own screen (local) among them."""
        rows = self.db.rows("devices", order="created")
        return [{"id": row["id"], "name": row.get("name") or "A Mac", "created": row.get("created"),
                 "lastSeen": row.get("last_seen"), "local": row["id"] == LOCAL_ID} for row in rows]

    def forget(self, device_id: str, asking: Optional[str] = None) -> None:
        """Revoke a paired screen's token, so it can't reach the host again: 404 for one that isn't paired, 409 for
        this Mac's own screen, whose token the host makes again as it starts, and for the screen asking."""
        row = self.db.get("devices", device_id)
        if row is None:
            raise HostError("There's no such device.", 404)
        if device_id == LOCAL_ID:
            raise HostError("Relay on this Mac connects with a token Relay Host keeps for it, so it can't be removed.",
                            409)
        if device_id == asking:
            raise HostError("This is the Mac you're asking from. Remove it from another Mac, or forget the pairing "
                            "in its Settings.", 409)
        self.db.delete("devices", device_id)
        log.info("removed the pairing of %s", row.get("name"))
