"""Transfer all: every session moves to another plan at once (design section 4.3).

One journal row covers the whole transfer, and each step is written to it before it happens:
1. the journal: the target, and each session's ID, state and plan;
2. every program is stopped, and each is confirmed gone by pid and start time;
3. the current plan becomes the target;
4. each session's program starts again with `claude --resume` in its own window, under the target;
5. each session that was mid-turn gets the continue message;
6. session.moved for each session, then one notice.

A host that dies partway finishes the journal when it starts (recover). A session is never started again while
its old program might be running, so one conversation never has two writers.
"""
from __future__ import annotations

import logging
import time
from typing import Optional
import uuid

from Host import HostError
from Host.config import HostConfig
from Host.db import HostDB, LIVE_STATES, update_session
from Host.ingest import exhausted, number
from Host.plans import Plans
from Host.sessions import Sessions, exclusive

log = logging.getLogger("relay.host")

CONTINUE = ("Continue from where the previous turn stopped. Read the saved conversation and existing tool results "
            "before repeating any action.")


def continue_id(transfer_id: str, session_id: str) -> str:
    """The continue message's prompt ID, the same however often a journal is finished, so it's queued once."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"relay-continue:{transfer_id}:{session_id}"))


def clock(ts: float) -> str:
    """3:40 PM, or Fri 3:40 PM when it's most of a day away."""
    pattern = "%a %-I:%M %p" if ts - time.time() > 20 * 3600 else "%-I:%M %p"
    return time.strftime(pattern, time.localtime(ts))


class Transfer:
    def __init__(self, db: HostDB, cfg: HostConfig, sessions: Sessions, plans: Plans, sync=None):
        self.db = db
        self.cfg = cfg
        self.sessions = sessions
        self.plans = plans
        # Ingest.poll, so the journal sees every hook already spooled: a turn that began a moment ago is mid-turn.
        self.sync = sync

    def _label(self, plan_id: Optional[str]) -> str:
        row = self.plans.get(plan_id) if plan_id else None
        return (row or {}).get("label") or f"Plan {plan_id}"

    def _save(self, tid: str, data: dict, phase: Optional[str] = None, finished: bool = False) -> None:
        fields = {"id": tid, "data": data}
        if phase:
            fields["phase"] = phase
        if finished:
            fields["finished"] = time.time()
        self.db.upsert("transfers", fields)

    def unfinished(self) -> list:
        return self.db.rows("transfers", "finished IS NULL", order="started")

    # The transfer

    def begin(self, target: str) -> dict:
        """Step 1: write the journal and announce the transfer. finish() does the rest."""
        self.plans.require(target)
        if self.sync is not None:
            try:
                self.sync()
            except Exception:
                log.exception("transfer: catching up on the spool failed; the journal uses what's stored")
        with exclusive(self.cfg):
            source = self.plans.current()
            if source == target:
                raise HostError(f"{self._label(target)} is already the current plan.", 409)
            entries = []
            for row in self.db.rows("sessions", "archived = 0", order="created"):
                if row.get("imported") and row.get("history_until") is None:
                    continue   # a conversation Relay hasn't run yet starts on the current plan whenever it does
                sent = bool(self.db.rows("prompts", "session = ? AND status = 'sent'", (row["id"],)))
                live = row.get("state") in LIVE_STATES or self.sessions.running(row)
                entries.append({"id": row["id"], "state": row.get("state"), "plan": row.get("plan"), "live": live,
                                # A pasted prompt not yet confirmed may have started a turn: count it as one.
                                "midTurn": row.get("state") in ("running", "needs_you", "error") or sent,
                                # Already running on the target: nothing to move.
                                "stay": live and row.get("plan") == target})
            tid = "tr_" + uuid.uuid4().hex[:12]
            with self.db.transaction():
                if self.unfinished():
                    raise HostError("A transfer is already running.", 409)
                self.db.upsert("transfers", {"id": tid, "target": target, "phase": "started", "started": time.time(),
                                             "finished": None,
                                             "data": {"from": source, "sessions": entries}})
                self.db.add_event(None, "transfer", {"id": tid, "target": target, "phase": "started",
                                                     "reason": "button"})
        log.info("transfer %s: to %s, %d sessions", tid, target, len(entries))
        return {"id": tid, "target": target, "phase": "started"}

    def run(self, target: str) -> dict:
        return self.finish(self.begin(target)["id"])

    def recover(self) -> list:
        """Finish every journal a host that died left unfinished."""
        return [self.finish(journal["id"]) for journal in self.unfinished()]

    def finish(self, tid: str) -> dict:
        """Steps 2 to 6. Safe to run again on the same journal: each session's progress is in it."""
        with exclusive(self.cfg):
            journal = self.db.get("transfers", tid)
            if journal is None:
                raise HostError(f"There's no transfer {tid}.", 404)
            data, target = journal["data"], journal["target"]
            source = data.get("from")
            if journal.get("finished"):
                return self._result(tid, target, journal.get("phase"), data)
            entries = data["sessions"]

            self._save(tid, data, "stopping")
            for entry in entries:
                if entry.get("stopped") or entry.get("stay") or entry.get("failed"):
                    continue
                row = self.db.get("sessions", entry["id"])
                if row is None:
                    entry["failed"] = "The session is gone."
                    self._save(tid, data)
                    continue
                if entry["live"] or self.sessions.running(row):
                    if not self.sessions.stop(entry["id"]):
                        entry["failed"] = "Its program wouldn't stop."
                        self._save(tid, data)
                        continue
                    self.sessions.settle_sent(entry["id"])
                entry["stopped"] = True
                self._save(tid, data)

            self._save(tid, data, "switching")
            self.plans.set_current(target)

            self._save(tid, data, "resuming")
            for entry in entries:
                if entry.get("resumed") or entry.get("stay") or entry.get("failed"):
                    continue
                row = self.db.get("sessions", entry["id"])
                if not entry["live"]:
                    update_session(self.db, entry["id"], plan=target)  # it starts on the target when it next runs
                elif self.sessions.running(row):
                    if row.get("plan") != target:
                        entry["failed"] = "Its old program is still running."
                        self._save(tid, data)
                        continue
                    # The new program started just before the host died: it's the target's already.
                else:
                    try:
                        self.sessions.resume(entry["id"], target)
                    except HostError as error:
                        entry["failed"] = str(error)
                        self._save(tid, data)
                        continue
                entry["resumed"] = True
                self._save(tid, data)

            self._save(tid, data, "continuing")
            for entry in entries:
                if entry.get("resumed") and entry.get("live") and entry.get("midTurn"):
                    self.sessions.queue_prompt(entry["id"], continue_id(tid, entry["id"]), CONTINUE)

            self._save(tid, data, "announcing")
            for entry in entries:
                if entry.get("moved") or not entry.get("resumed"):
                    continue
                if entry.get("plan") != target:
                    self.db.add_event(entry["id"], "session.moved",
                                      {"from": entry.get("plan"), "to": target, "reason": "transfer"})
                entry["moved"] = True
                self._save(tid, data)
            failed = [e["id"] for e in entries if e.get("failed")]
            if not data.get("announced"):
                self.db.add_event(None, "notice", {"text": self._notice(source, target, entries),
                                                   "level": "warn" if failed else "info"})
                data["announced"] = True
            phase = "failed" if failed else "done"
            if failed:
                self.plans.cool(target)
            self._save(tid, data, phase, finished=True)
            self.db.add_event(None, "transfer", {"id": tid, "target": target, "phase": phase, "reason": "button"})
            log.info("transfer %s: %s, %d failed", tid, phase, len(failed))
            return self._result(tid, target, phase, data)

    @staticmethod
    def _result(tid: str, target: str, phase: Optional[str], data: dict) -> dict:
        entries = data.get("sessions", [])
        return {"id": tid, "target": target, "phase": phase,
                "moved": [e["id"] for e in entries if e.get("moved")],
                "failed": [e["id"] for e in entries if e.get("failed")]}

    def _reset(self, plan_id: Optional[str]) -> Optional[float]:
        """When a limited plan's exhausted windows reset, from Claude Code's own numbers only."""
        row = self.plans.get(plan_id) if plan_id else None
        resets = [w["resetsAt"] for w in exhausted((row or {}).get("usage"), time.time()) if number(w.get("resetsAt"))]
        return max(resets) if resets else None

    def _notice(self, source: Optional[str], target: str, entries: list) -> str:
        text = f"Moved to {self._label(target)}"
        reset = self._reset(source)
        if reset:
            text += f" · {self._label(source)} resets {clock(reset)}"
        failed = [e for e in entries if e.get("failed")]
        if failed:
            text += f" · {len(failed)} session{'s' if len(failed) > 1 else ''} couldn't move: {failed[0]['failed']}"
        return text
