"""Relay Host's SQLite store: numbered events, sessions, plans, prompts, settings, devices, transfer journals and
served folders. One connection per thread, WAL mode, so the daemon loop, the API's request threads and a CLI
process can all read and write at once."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Iterator, Optional

from Host.titles import readable_title

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, session TEXT,
                                  type TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_session ON events(session, seq);
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, plan TEXT, cwd TEXT, title TEXT, state TEXT, created REAL,
                                    updated REAL, transcript TEXT, model TEXT, permission_mode TEXT, pid INTEGER,
                                    pid_start TEXT, archived INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS sessions_live ON sessions(state, archived);
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY, label TEXT, priority INTEGER, config TEXT, usage TEXT,
                                 status TEXT, cooldown_until REAL, auth TEXT);
CREATE TABLE IF NOT EXISTS prompts(id TEXT PRIMARY KEY, session TEXT, text TEXT, status TEXT, created REAL,
                                   sent REAL, delivered REAL);
CREATE INDEX IF NOT EXISTS prompts_session ON prompts(session, status, created);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, name TEXT, token_hash TEXT UNIQUE, created REAL,
                                   last_seen REAL);
CREATE TABLE IF NOT EXISTS transfers(id TEXT PRIMARY KEY, target TEXT, phase TEXT, data TEXT, started REAL,
                                     finished REAL);
CREATE INDEX IF NOT EXISTS transfers_open ON transfers(started) WHERE finished IS NULL;
CREATE TABLE IF NOT EXISTS folders(name TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE,
                                   spawn TEXT NOT NULL DEFAULT 'same-dir', added REAL);
CREATE TABLE IF NOT EXISTS dismissed(seq INTEGER PRIMARY KEY, t REAL);
CREATE TABLE IF NOT EXISTS pairings(code_hash TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL);
"""

TABLES = ("sessions", "plans", "prompts", "devices", "transfers")
# Columns added since a table was first made, and the column a database from an older host fills one from, if any.
ADDED_COLUMNS = {"sessions": (("remote", "TEXT"), ("effort", "TEXT"), ("revived", "REAL"), ("last_start", "REAL"),
                            ("last_activity", "REAL", "updated"), ("rc_pending", "REAL"), ("launched", "REAL"),
                            ("waiting", "INTEGER"), ("ended", "REAL")),
                 "folders": (("window", "TEXT"),)}
# Columns an older host leaves empty in the rows it adds, filled from the row each time the store opens, so that a host
# rolled back and then forward finds them. A folder that host added runs its server in rc-<name>, where it ran before
# folders' windows had names of their own (Host.folders.window_name). A session it started itself, as the chat window
# had it do, is a Remote Control chat window, the one kind of session Relay runs now (hunt 2B C1).
FILLED = {"folders": (("window", "'rc-' || name"),), "sessions": (("remote", "'window'"),)}
# Columns stored as JSON text and decoded on the way out.
JSON_COLUMNS = {"plans": ("usage", "auth"), "transfers": ("data",)}


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _load(text: Optional[str]) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


class HostDB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            os.close(os.open(str(self.path), os.O_CREAT | os.O_WRONLY, 0o600))
        self._local = threading.local()
        self.conn().executescript(SCHEMA)  # executescript commits on its own; IF NOT EXISTS makes it safe to repeat
        self._add_columns()

    def _add_columns(self) -> None:
        """Columns added since a table was first made: a database from an older host gains them, empty or filled
        from the column named. Then what an older host left empty is filled in (FILLED)."""
        conn = self.conn()
        for table, columns in ADDED_COLUMNS.items():
            have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, kind, *seed in columns:
                if name not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                    if seed:
                        conn.execute(f"UPDATE {table} SET {name} = {seed[0]}")
        for table, columns in FILLED.items():
            for name, value in columns:
                conn.execute(f"UPDATE {table} SET {name} = {value} WHERE {name} IS NULL")
        conn.commit()

    def conn(self) -> sqlite3.Connection:
        """This thread's connection. Each thread gets its own, as sqlite3 requires."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=15000")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """A write transaction (BEGIN IMMEDIATE). Nested use joins the outer one."""
        conn = self.conn()
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    @contextmanager
    def snapshot(self) -> Iterator[sqlite3.Connection]:
        """A read transaction: every read inside it sees the same moment."""
        conn = self.conn()
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            conn.execute("COMMIT")

    # Events

    def add_event(self, session: Optional[str], type: str, data: dict, t: Optional[float] = None) -> int:
        with self.transaction() as conn:
            cursor = conn.execute("INSERT INTO events(t, session, type, data) VALUES (?, ?, ?, ?)",
                                  (time.time() if t is None else float(t), session, type, _dump(data)))
            return int(cursor.lastrowid)

    def notice(self, text: str, level: str = "warn", chat: Optional[str] = None, action: Optional[str] = None) -> int:
        """Store a host-wide notice, which every screen shows: a warning stays until Charles dismisses it
        (dismiss_warning). `chat` names the chat one waits for him on (Sessions._wait_for_charles), and `action` the
        button a screen shows with it: "restart" (Restart now, POST /v1/restart). Its seq."""
        data = {"level": level, "text": text}
        if chat is not None:
            data["chat"] = chat
        if action is not None:
            data["action"] = action
        return self.add_event(None, "notice", data)

    @staticmethod
    def _event(row: sqlite3.Row) -> dict:
        return {"seq": row["seq"], "t": row["t"], "session": row["session"], "type": row["type"],
                "data": _load(row["data"])}

    def events_after(self, seq: int, limit: int = 500) -> list:
        rows = self.conn().execute("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                                   (int(seq), int(limit))).fetchall()
        return [self._event(row) for row in rows]

    def warnings_since(self, t: float, keep: Optional[int] = None) -> list:
        """The host-wide warn notices stored at or after t that Charles hasn't dismissed (dismiss_warning), oldest
        first, and the one `keep` names, however old."""
        rows = self.conn().execute("SELECT * FROM events WHERE session IS NULL AND type = 'notice' AND (t >= ? OR "
                                   "seq = ?) AND seq NOT IN (SELECT seq FROM dismissed) ORDER BY seq",
                                   (float(t), -1 if keep is None else int(keep))).fetchall()
        return [event for event in map(self._event, rows) if (event["data"] or {}).get("level") == "warn"]

    def dismiss_warning(self, seq: int) -> bool:
        """Note that Charles dismissed the host-wide warn notice `seq`. False when it's no such notice, or one he
        dismissed already."""
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM events WHERE seq = ? AND session IS NULL AND type = 'notice' AND "
                               "seq NOT IN (SELECT seq FROM dismissed)", (int(seq),)).fetchone()
            if row is None or (self._event(row)["data"] or {}).get("level") != "warn":
                return False
            conn.execute("INSERT INTO dismissed(seq, t) VALUES (?, ?)", (int(seq), time.time()))
            return True

    def last_seq(self) -> int:
        row = self.conn().execute("SELECT MAX(seq) FROM events").fetchone()
        return int(row[0] or 0)

    # Settings

    def setting(self, key: str, default: Any = None) -> Any:
        row = self.conn().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return default if row is None else _load(row["value"])

    def settings(self, prefix: str) -> dict:
        """Every setting whose key starts with `prefix`, read at once: {key: value}."""
        pattern = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self.conn().execute("SELECT key, value FROM settings WHERE key LIKE ? ESCAPE '\\'", (pattern,))
        return {row["key"]: _load(row["value"]) for row in rows if row["key"].startswith(prefix)}

    def set_setting(self, key: str, value: Any) -> None:
        with self.transaction() as conn:
            conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, _dump(value)))

    # Rows

    def _decode(self, table: str, row: Optional[sqlite3.Row]) -> Optional[dict]:
        if row is None:
            return None
        item = dict(row)
        for column in JSON_COLUMNS.get(table, ()):
            item[column] = _load(item.get(column))
        return item

    def upsert(self, table: str, row: dict) -> None:
        """Insert the row, or update only the columns it names."""
        if table not in TABLES or "id" not in row:
            raise ValueError(f"can't upsert {table!r} without an id")
        values = {k: (_dump(v) if k in JSON_COLUMNS.get(table, ()) and v is not None else v)
                  for k, v in row.items()}
        columns = list(values)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != "id") or "id = excluded.id"
        with self.transaction() as conn:
            conn.execute(f"INSERT INTO {table}({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
                         f"ON CONFLICT(id) DO UPDATE SET {updates}", [values[c] for c in columns])

    def update(self, table: str, row: dict) -> bool:
        """Update only the columns the row names, of a row that's there: unlike upsert, never a new row. What reads
        and writes a plan on a thread of its own (a usage reading, a sign-in check) uses it, so a plan removed
        meanwhile stays gone. True when a row was updated."""
        if table not in TABLES or "id" not in row or len(row) < 2:
            raise ValueError(f"can't update {table!r} without an id and a column")
        values = {k: (_dump(v) if k in JSON_COLUMNS.get(table, ()) and v is not None else v)
                  for k, v in row.items() if k != "id"}
        sets = ", ".join(f"{c} = ?" for c in values)
        with self.transaction() as conn:
            cursor = conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*values.values(), row["id"]])
            return cursor.rowcount > 0

    def get(self, table: str, id: str) -> Optional[dict]:
        if table not in TABLES:
            raise ValueError(table)
        return self._decode(table, self.conn().execute(f"SELECT * FROM {table} WHERE id = ?", (id,)).fetchone())

    def rows(self, table: str, where: str = "", params: tuple = (), order: str = "") -> list:
        if table not in TABLES:
            raise ValueError(table)
        sql = f"SELECT * FROM {table}" + (f" WHERE {where}" if where else "") + (f" ORDER BY {order}" if order else "")
        return [self._decode(table, row) for row in self.conn().execute(sql, params).fetchall()]

    def delete(self, table: str, id: str) -> None:
        if table not in TABLES:
            raise ValueError(table)
        with self.transaction() as conn:
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (id,))


# Session states (API contract): a program runs in the first five; parked and stopped have none. needs_you is for
# legacy rows only: a turn an earlier Relay held an approval for, which a chat could be in when that host was upgraded.
LIVE_STATES = ("starting", "idle", "running", "needs_you", "error")
MID_TURN = ("running", "needs_you")
# LIVE_STATES in a query, which sessions_live serves. Its state comes first, so a query of archived alone, read in the
# table's own order, keeps it.
LIVE_SQL = "state IN ({})".format(", ".join(f"'{state}'" for state in LIVE_STATES))


def rest_state(state: Optional[str]) -> str:
    """Where a session goes when its program ends: stopped mid-turn or before it started, else parked."""
    return "stopped" if state in {*MID_TURN, "starting"} else "parked"


def set_state(db: HostDB, session_id: str, state: str, error: Optional[str] = None) -> bool:
    """Change a session's state and store its session.state event. `updated` is when the state last changed. One that
    runs again, whatever started it, no longer waits for Charles (Sessions.notices)."""
    with db.transaction():
        row = db.get("sessions", session_id)
        if row is None or (row.get("state") == state and error is None):
            return False
        fields = {"id": session_id, "state": state, "updated": time.time()}
        if state in LIVE_STATES:
            fields["waiting"] = None
        db.upsert("sessions", fields)
        db.add_event(session_id, "session.state", {"state": state, "error": error})
    return True


def update_session(db: HostDB, session_id: str, **fields) -> bool:
    """Change a session's fields, and store a session.updated event for a change a client shows."""
    with db.transaction():
        row = db.get("sessions", session_id)
        if row is None:
            return False
        changed = {k: v for k, v in fields.items() if row.get(k) != v}
        if not changed:
            return False
        db.upsert("sessions", {"id": session_id, **changed})
        if set(changed) & {"title", "model", "plan", "permission_mode", "cwd", "archived"}:
            db.add_event(session_id, "session.updated", {"session": session_object(db.get("sessions", session_id))})
    return True


# Claude Code makes worktrees in the project's own .claude/worktrees.
WORKTREE = re.compile(r"\A(.+?)/\.claude/worktrees/[^/]+(?:/|\Z)")


def folder_name(cwd: Optional[str]) -> Optional[str]:
    """The folder a session belongs to, as Claude's sidebar groups it: a worktree belongs to the project it was made
    from."""
    cwd = (cwd or "").rstrip("/")
    worktree = WORKTREE.match(cwd)
    return os.path.basename(worktree.group(1) if worktree else cwd) or None


# A session as Relay Host records it in its events (session.created, session.updated) and lists it on the command line.
# Plans live in plans.py, because a plan's status depends on the time and its sign-in.

def session_object(row: dict) -> dict:
    cwd = row.get("cwd") or ""
    return {"id": row["id"], "plan": row.get("plan"), "cwd": cwd or None, "project": folder_name(cwd),
            "title": readable_title(row["title"]) or None if row.get("title") else None,
            "state": row.get("state"), "created": row.get("created"),
            "updated": row.get("updated"), "model": row.get("model"), "permissionMode": row.get("permission_mode"),
            "archived": bool(row.get("archived"))}
