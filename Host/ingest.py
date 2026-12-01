"""Ingest: the hooks' spool becomes numbered events and session states.

Each poll reads the spool lines written since the last one (byte offsets live in settings, in the same transaction
as the events they produce, so no line is read twice even across a crash). What comes in is the hooks' and the
status line's: a chat's state, its title, model and effort, and the plan's usage. What a chat said stays out of the
events, which no screen reads (Claude's apps show it) and every stream carries: a prompt keeps only whether it was
Relay's own. A spool file whose every line has been read, once its chat is at rest, is emptied, so it never grows for
ever. A record that can't be handled is logged and skipped, so one bad line never stalls ingest.
"""
from __future__ import annotations

from datetime import datetime
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Optional

from Contracts.c1_prompt_delivery import WRAPPER
from Host.config import HostConfig
from Host.db import HostDB, LIVE_STATES, rest_state, session_object, set_state, update_session
from Host.folders import Folders
from Host.tmux import HostTmux

log = logging.getLogger("relay.host")

LIMIT_FALLBACK = 300.0  # how long a plan counts as limited after a rate_limit failure when no window shows why
TITLE_CHARS = 60
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # the levels `claude --effort` takes
# What Relay pastes to carry on a turn that a move, a restart or a crash cut off (Host.sessions). Ingest knows it so
# that a prompt of Charles's own fails one still waiting (Ruling 19), and Relay's own is never taken for his.
CONTINUE = ("Continue from where the previous turn stopped. Read the saved conversation and existing tool results "
            "before repeating any action.")


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_iso(value) -> Optional[float]:
    """An ISO time as Unix seconds, with the Z Claude Code ends one with for UTC (2026-12-18T19:35:26.664Z). None for
    anything else."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def strip_wrapper(text: str) -> str:
    """Claude Code 2.1.330 wraps a long paste in <pasted_content id="X">…</pasted_content id="X"> (contract C1)."""
    match = WRAPPER.match(text)
    return match.group(2) if match else text


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


MENTION = re.compile(r'@"([^"]*)"\s*|@(\S+)\s*')  # an @-mention of a file: quoted (spaces allowed) or one word
UPLOAD_NAME = re.compile(r"[0-9a-f]{8}-(.+)", re.DOTALL)


def readable_title(prompt: str) -> str:
    """What a chat is titled by, from its first prompt: the prompt without the @-mentions of files at its start, which
    Claude's apps put there for an attachment (`@"/…/uploads/<chat>/4c888deb-Plan.docx" Help me with this`). A prompt
    of only mentions is titled by the first one's file name, without the upload's 8-hex prefix. A mention cut off
    before its closing quote has no name to give. An @ anywhere else stays."""
    rest, first = prompt.lstrip(), None
    while rest.startswith("@"):
        found = MENTION.match(rest) if not rest.startswith('@"') or rest.find('"', 2) > 0 else None
        if found is None:
            if rest.startswith('@"'):
                return ""  # a stored title cut off inside the quotes
            break
        if first is None:
            first = found.group(1) if found.group(1) is not None else found.group(2)
        rest = rest[found.end():]
    if rest.strip() or first is None:
        return rest
    path = Path(first)
    upload = UPLOAD_NAME.fullmatch(path.name) if path.parent.parent.name == "uploads" else None
    return upload.group(1) if upload else path.name


def cut_title(text: str) -> str:
    """A title from what was asked: its first line, without leading file mentions, cut short with an ellipsis that
    shows it was cut."""
    line = " ".join(next((line for line in readable_title(text).splitlines() if line.strip()), "").split())
    return line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…"


def usage_from(limits: dict, now: float) -> dict:
    """The API's usage object from a status line's rate_limits. A window Claude Code didn't report is null."""
    def window(raw):
        if not isinstance(raw, dict) or not number(raw.get("used_percentage")):
            return None
        resets = raw.get("resets_at")
        return {"usedPercentage": float(raw["used_percentage"]), "resetsAt": float(resets) if number(resets) else None}
    return {"fiveHour": window(limits.get("five_hour")), "sevenDay": window(limits.get("seven_day")),
            "observedAt": now}


def exhausted(usage: Optional[dict], now: float) -> list:
    """The windows at 100% or more that haven't reset."""
    if not isinstance(usage, dict):
        return []
    found = []
    for name in ("fiveHour", "sevenDay"):
        window = usage.get(name)
        if isinstance(window, dict) and number(window.get("usedPercentage")) and window["usedPercentage"] >= 100:
            resets = window.get("resetsAt")
            if not number(resets) or resets > now:
                found.append(window)
    return found


def full_windows(usage: Optional[dict], now: float) -> list:
    """Every window at 100% or more that hasn't reset, the latest reading's and the /usage screen's. Once a usage-limit
    failure or the screen has made a plan full (limit_ends), these say when it has room again."""
    return exhausted(usage, now) + exhausted(usage.get("screen") if isinstance(usage, dict) else None, now)


def limit_ends(usage: Optional[dict], now: float) -> list:
    """When each thing that makes a plan full ends, or None where Claude Code didn't say (Ruling 38): a usage-limit
    failure, at its limitedUntil, and each window the /usage screen read at 100% or more that hasn't reset. A status
    line's 100% makes no plan full by itself: one read a week as full four minutes after /usage read it at 62%, and
    the plan wasn't."""
    if not isinstance(usage, dict):
        return []
    ends = [window.get("resetsAt") for window in exhausted(usage.get("screen"), now)]
    until = usage.get("limitedUntil")
    if number(until) and until > now:
        ends.append(until)
    return ends


def is_limited(usage: Optional[dict], now: float) -> bool:
    """Whether the plan is full (limit_ends): what a move refuses, the release check holds for and the panel shows."""
    return bool(limit_ends(usage, now))


def _same_usage(a: Optional[dict], b: Optional[dict]) -> bool:
    a, b = a or {}, b or {}
    return all(a.get(k) == b.get(k) for k in ("fiveHour", "sevenDay", "models", "limitedUntil", "screen"))


def _signature(found: os.stat_result) -> tuple:
    """What tells a spool file that has changed from one that hasn't: its size, when it was written, and its inode."""
    return found.st_size, found.st_mtime_ns, found.st_ino


class Ingest:
    def __init__(self, db: HostDB, cfg: HostConfig):
        self.db = db
        self.cfg = cfg
        self._lock = threading.RLock()
        # Each spool file as this process's last poll of it left it: {name: (its _signature then, the offset it was read
        # to)}, or None to look at it again. One that hasn't changed since, and doesn't wait to be emptied, isn't read.
        self._seen = {}

    def poll(self) -> int:
        """Read everything new. Returns how many spool records were handled. Nothing new, nothing is written: the
        write transaction opens only for the files there's something to do with (_due)."""
        with self._lock:
            due = self._due()
            if not due:
                return 0
            with self.db.transaction():
                count, seen = self._read_spool(due)
            self._seen.update(seen)  # only once it's stored
            return count

    # Reading

    def _due(self) -> list:
        """The spool files a poll reads: each this process hasn't read, or that has changed since it did, and each
        read to its end whose chat has come to rest since, to be emptied."""
        due = []
        for path in sorted(Path(self.cfg.spool).glob("*.jsonl")):
            try:
                found = path.stat()
            except FileNotFoundError:
                continue
            seen = self._seen.get(path.name)
            if seen is None or seen[0] != _signature(found):
                due.append(path)
            elif seen[1] and seen[1] == found.st_size and self._at_rest(path.stem):
                due.append(path)
        return due

    def _read_spool(self, paths: list) -> tuple:
        """Read the files from where the store says each was read to, which another process's poll, a command's, may
        have moved on. How many records were handled, and each file as it was left (_seen)."""
        count, seen = 0, {}
        plans = {os.path.realpath(p["config"]): p["id"] for p in self.db.rows("plans") if p.get("config")}
        offsets = self.db.settings("spool:")
        conn = self.db.conn()
        for path in paths:
            key = "spool:" + path.name
            offset = int(offsets.get(key, 0) or 0)
            try:
                found = path.stat()
            except FileNotFoundError:
                continue
            size = found.st_size
            if size < offset:
                offset = 0  # the file was replaced or emptied, so everything in it is new
            seen[path.name] = (_signature(found), offset)
            if size == offset:
                if offset and self._at_rest(path.stem):  # every line read, in a poll before this one
                    self._empty(path, key, offset)
                    seen[path.name] = None  # emptied, or a hook was at it: the next poll looks again
                continue
            with open(path, "rb") as stream:
                stream.seek(offset)
                chunk = stream.read(size - offset)
            end = chunk.rfind(b"\n") + 1
            if not end:
                continue  # a line the hook is still writing
            for line in chunk[:end].split(b"\n"):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    log.warning("ingest: skipped an unreadable line in %s", path.name)
                    continue
                if not isinstance(record, dict):
                    continue
                conn.execute("SAVEPOINT record")
                try:
                    self._record(path.stem, record, plans)
                    count += 1
                except Exception:
                    conn.execute("ROLLBACK TO record")
                    log.exception("ingest: skipped a %s record in %s", record.get("event"), path.name)
                finally:
                    conn.execute("RELEASE record")
            self.db.set_setting(key, offset + end)
            seen[path.name] = (_signature(found), offset + end)
        return count, seen

    def _at_rest(self, stem: str) -> bool:
        """Whether the chat a spool file is named after is at rest, its program gone: or not one Relay knows."""
        row = self.db.get("sessions", stem)
        return row is None or row.get("state") not in LIVE_STATES

    def _empty(self, path: Path, key: str, offset: int) -> None:
        """Empty a spool file every line of which a poll before this one has read and stored. Under the lock each hook
        takes to write its line (Host/hook.py), and only while nothing has come since: a line on its way holds the
        file until the next poll, and one written after lands in the emptied file, to be read from its start. Never
        removed: a hook that has the file open would write into one that's gone."""
        try:
            fd = os.open(str(path), os.O_RDWR)
        except OSError:  # gone, or not Relay's to write: it stays as it is, and is read on as ever
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.fstat(fd).st_size != offset:
                return
            os.ftruncate(fd, 0)
        except BlockingIOError:
            return  # a hook is writing to it
        except OSError as error:
            log.warning("ingest: couldn't empty %s: %s", path.name, error)
            return
        finally:
            os.close(fd)  # closing releases the lock
        self.db.set_setting(key, 0)

    def _record(self, stem: str, record: dict, plans: dict) -> None:
        event = record.get("event")
        data = record.get("data") if isinstance(record.get("data"), dict) else {}
        t = float(record["t"]) if number(record.get("t")) else time.time()
        sid = record.get("relay") or data.get("session_id") or stem
        session = self.db.get("sessions", sid)
        config = record.get("config")
        plan = plans.get(os.path.realpath(config)) if config else None
        plan = plan or (session or {}).get("plan")
        if event == "statusline":
            self._statusline(session, plan, data, t)
            return
        if session is None and event == "SessionStart" and not record.get("relay") and plan:
            session = self._adopt(sid, data, plan, t)  # a chat one of Relay's Remote Control servers started
        if session is None:
            return  # not a session Relay started
        if self._foreign(session, record):
            self._from_another_program(session, event, data, t, record, plan)
            return
        self._handle(session, event, data, t, record, plan)

    def _handle(self, session, event, data, t, record, plan):
        handler = getattr(self, "_on_" + str(event).replace(".", "_"), None)
        if handler is not None:
            handler(session, data, t, record, plan)

    @staticmethod
    def _foreign(session: dict, record: dict) -> bool:
        """Whether the record comes from a program other than the one the row follows. A chat window's row follows
        Relay's own program for it, which carries RELAY_SESSION; a server's chat carries none."""
        remote, relay = session.get("remote"), record.get("relay")
        return (remote == "window" and not relay) or (remote == "server" and bool(relay))

    def _from_another_program(self, s, event, data, t, record, plan):
        """A hook from another program with this conversation open. When one of Relay's servers takes up a chat
        that's in a window of Relay's own (it starts, or a prompt reaches it there), the row follows that program
        from then on: Relay's prompts for its window are dropped, and Sessions.reap stops the window, so the
        conversation keeps one program, and tells Charles (Sessions.yield_window). Anything else from another
        program, such as the server's program for a moved chat ending late, says nothing about the program the row
        follows."""
        if s.get("remote") != "window" or event not in ("SessionStart", "UserPromptSubmit") or self._stale(s, t):
            return
        log.warning("ingest: another program took up %s, so Relay's window for it gives way", s["id"])
        self.db.upsert("sessions", {"id": s["id"], "remote": "server"})
        for prompt in self.db.rows("prompts", "session = ? AND status IN ('queued', 'sent')", (s["id"],)):
            self.db.upsert("prompts", {"id": prompt["id"], "status": "failed"})
            self.db.add_event(s["id"], "prompt.status", {"id": prompt["id"], "status": "failed"})
        self._handle(self.db.get("sessions", s["id"]), event, data, t, record, plan)

    def _adopt(self, sid: str, data: dict, plan: str, t: float) -> dict:
        self.db.upsert("sessions", {"id": sid, "plan": plan, "cwd": data.get("cwd"), "state": "idle", "created": t,
                                    "updated": t, "transcript": data.get("transcript_path"), "remote": "server",
                                    "last_activity": t})  # begun in Claude's apps
        session = self.db.get("sessions", sid)
        self.db.add_event(sid, "session.created", {"session": session_object(session)}, t)
        return session

    @staticmethod
    def _stale(session: dict, t: float) -> bool:
        """An event from the program Relay replaced: Relay set this session starting after the event happened."""
        return session.get("state") == "starting" and t < (session.get("updated") or 0)

    # Hooks

    def _on_SessionStart(self, s, data, t, record, plan):
        # A chat its server brings back after a restart says so here, and one that runs again ended for nothing. A
        # compaction starts the session again in the program that runs it, whose background work runs on.
        fields = {"ended": None} if data.get("source") == "compact" else {"last_start": t, "ended": None}
        if data.get("transcript_path"):
            fields["transcript"] = str(data["transcript_path"])
        if isinstance(data.get("model"), str) and data["model"]:
            fields["model"] = data["model"]
        update_session(self.db, s["id"], **fields)
        if data.get("source") == "compact" and s.get("state") != "starting":
            return  # auto-compaction starts the session again mid-turn; the turn carries on
        if not self._stale(s, t):
            set_state(self.db, s["id"], "idle")

    def _on_UserPromptSubmit(self, s, data, t, record, plan):
        text = strip_wrapper(str(data.get("prompt") or ""))
        prompt = self._match_prompt(s["id"], text)
        if prompt is not None:
            self.db.upsert("prompts", {"id": prompt["id"], "status": "delivered", "delivered": t})
            self.db.add_event(s["id"], "prompt.status", {"id": prompt["id"], "status": "delivered"})
        # What was asked stays out: only whether Relay pasted it, which _relays_turn reads.
        self.db.add_event(s["id"], "message.user", {"promptId": prompt["id"] if prompt else None})
        fields = self._mode(data)
        if prompt is None:
            fields["last_activity"] = t  # typed in Claude's apps, not pasted by Relay
        if not s.get("title"):
            title = cut_title(text)
            if title:
                fields["title"] = title
        if fields:
            update_session(self.db, s["id"], **fields)
        if not self._stale(s, t):
            if normalize(text) != normalize(CONTINUE):
                self._moved_on(s, t)
            set_state(self.db, s["id"], "running")

    def _moved_on(self, s: dict, t: float) -> None:
        """A prompt of Charles's own reached the program Relay last started for this conversation: a continue message
        still waiting there fails, so a cut-off turn never carries on after he has moved on (Ruling 19)."""
        if t < (s.get("launched") or 0):
            return  # it reached the program before
        for prompt in self.db.rows("prompts", "session = ? AND status = 'queued' AND text = ?", (s["id"], CONTINUE)):
            self.db.upsert("prompts", {"id": prompt["id"], "status": "failed"})
            self.db.add_event(s["id"], "prompt.status", {"id": prompt["id"], "status": "failed"})
            log.info("ingest: %s got a prompt of Charles's own, so its continue message failed", s["id"])

    def _on_Stop(self, s, data, t, record, plan):
        fields = self._effort(data)
        if not self._relays_turn(s["id"]):
            fields["last_activity"] = t  # the reply to a prompt typed in Claude's apps
        if fields:
            update_session(self.db, s["id"], **fields)
        if not self._stale(s, t):
            set_state(self.db, s["id"], "idle")

    def _on_StopFailure(self, s, data, t, record, plan):
        error = str(data.get("error") or "unknown")
        if self._stale(s, t):
            return
        log.info("ingest: %s's turn failed (%s)", s["id"], error)
        set_state(self.db, s["id"], "error", error=error)
        if error == "rate_limit":
            self._mark_limited(plan, t)

    def _on_SessionEnd(self, s, data, t, record, plan):
        """The chat's program ended. Charles ended it, with /exit, /clear or a sign-out, so it rests. Claude Code
        2.1.330 says "other" when its program was told to end, by SIGTERM or SIGHUP, as a restart of the mini or tmux
        going does: then a Remote Control chat is left as it was, and Sessions.reap and revive find its program gone
        and bring it back, as after a crash. Relay's own stops set the state themselves: a chat Relay rested before its
        program ended, as one it parks on its 4090 record (Sessions.park_ended_in_apps), stays so. A server's chat
        whose own server still runs (Folders.own_server_runs) is left as it was too, with when it ended: a server
        that's stopping ends its chats first, and exits a moment later, so whether the chat comes back with the
        server's others or rests, as one ended or archived in Claude's apps, is Sessions.rest_ended's to say once that
        moment has passed. Not one an earlier server left running, which Relay ends once the folder's next server serves
        (Servers.left_over): its own server has gone, and it's left for revive."""
        if self._stale(s, t):
            return
        sid, reason = s["id"], data.get("reason")
        if reason == "other":
            remote = s.get("remote")
            if s.get("state") not in LIVE_STATES:  # Relay stopped its program, and rested it as it did
                log.info("ingest: %s ended (other): it was %s, so it stays %s", sid, s.get("state"), s.get("state"))
                return
            if remote == "window":
                log.info("ingest: %s ended (other): it was told to end, so it comes back once its program has gone",
                         sid)
                return
            if remote == "server":
                if Folders(self.db, self.cfg).own_server_runs(s, HostTmux(self.cfg)):
                    update_session(self.db, sid, ended=t)
                    log.info("ingest: %s ended (other) while its server still runs: it rests unless that server is "
                             "stopping", sid)
                else:
                    log.info("ingest: %s ended (other) after its server had gone: it comes back with that server's "
                             "others", sid)
                return
        state = rest_state(s.get("state"))
        log.info("ingest: %s ended (%s), so it rests as %s", sid, reason or "no reason given", state)
        set_state(self.db, sid, state)

    # Status line

    def _statusline(self, s, plan_id, data, t):
        if s is not None:
            fields = {}
            name = data.get("session_name")
            if isinstance(name, str) and name.strip():
                fields["title"] = name.strip()[:200]
            model = data.get("model")
            if isinstance(model, dict) and isinstance(model.get("id"), str) and model["id"]:
                fields["model"] = model["id"]
            fields.update(self._effort(data))
            if fields:
                update_session(self.db, s["id"], **fields)
        limits = data.get("rate_limits")
        plan = self.db.get("plans", plan_id) if plan_id else None
        if plan is None or not isinstance(limits, dict):
            return  # before the first reply Claude Code reports no rate_limits, which says nothing
        old = plan.get("usage") or {}
        usage = usage_from(limits, t)
        if number(old.get("limitedUntil")) and old["limitedUntil"] > t:
            usage["limitedUntil"] = old["limitedUntil"]  # a rate_limit failure counts until its time passes
        if isinstance(old.get("models"), dict):
            usage["models"] = old["models"]  # each model's own week, which only the /usage screen reports
        if isinstance(old.get("screen"), dict):
            usage["screen"] = old["screen"]  # only the /usage screen's next reading replaces its last (Ruling 38)
        changed = not _same_usage(old, usage)
        if not self.db.update("plans", {"id": plan_id, "usage": usage}):
            return  # removed meanwhile: it stays gone
        if changed:
            self.db.add_event(None, "plan.usage", {"plan": plan_id, "usage": usage})

    def _mark_limited(self, plan_id, t):
        plan = self.db.get("plans", plan_id) if plan_id else None
        if plan is None:
            return
        usage = dict(plan.get("usage") or {"fiveHour": None, "sevenDay": None, "observedAt": None})
        # A real failure: every window at 100% says when it ends, a status line's too, which the failure bears out.
        resets = [w["resetsAt"] for w in full_windows(usage, t) if number(w.get("resetsAt"))]
        usage["limitedUntil"] = max(resets) if resets else t + LIMIT_FALLBACK
        if not self.db.update("plans", {"id": plan_id, "usage": usage}):
            return  # removed meanwhile: it stays gone
        self.db.add_event(None, "plan.usage", {"plan": plan_id, "usage": usage})

    # Prompts and turns

    @staticmethod
    def _mode(data) -> dict:
        mode = data.get("permission_mode")
        return {"permission_mode": mode} if isinstance(mode, str) and mode else {}

    @staticmethod
    def _effort(data) -> dict:
        """The effort the turn ran at, which Stop and the status line report as {"level": "high"}: a moved or revived
        chat is started with it again."""
        effort = data.get("effort")
        level = effort.get("level") if isinstance(effort, dict) else None
        return {"effort": level} if level in EFFORTS else {}

    def _relays_turn(self, sid: str) -> bool:
        """Whether the turn ending began with a prompt Relay pasted, such as the continue message, rather than one
        typed in Claude's apps."""
        row = self.db.conn().execute("SELECT data FROM events WHERE session = ? AND type = 'message.user' "
                                     "ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()
        return bool(row and (json.loads(row["data"]) or {}).get("promptId"))

    def _match_prompt(self, sid: str, text: str):
        target = normalize(text)
        for prompt in self.db.rows("prompts", "session = ? AND status = 'sent'", (sid,), order="sent, created"):
            if normalize(strip_wrapper(prompt.get("text") or "")) == target:
                return prompt
        return None
