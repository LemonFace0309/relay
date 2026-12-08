"""Transfer all: every session moves to another plan at once (design section 4.3).

A target that's signed out, whose sign-in has expired, or that has no room is refused before anything stops. One
journal row covers the whole transfer, and each step is written to it before it happens:
1. the journal: the target, the Claude Code it starts everything on, and each live session's ID, state and plan,
   and whether a server runs it. A chat Charles ended or archived in Claude's apps is never in it: one whose record
   says so parks, and one its server ended for them, which serves on, rests (Sessions.rest_ended), first;
2. the Remote Control servers stop, and the chats they started with them; then every other program is stopped, and
   each is confirmed gone by pid and start time;
3. rc-settings.json is brought up to date, now that no server holds it, the current plan becomes the target, and the
   servers start under it;
4. each chat still open, with a prompt or a reply in the last three days (a chat window quieter than that is
   closed: Sessions.close_idle), starts again with `claude --resume … --remote-control` in its own window, under the
   target, once no other program has its conversation open: a moment is given for one finishing, then it's left where
   it is. Any other stays on disk, at rest;
5. each session whose program ran background work gets a message asking Claude to restart what's still needed
   (CONTINUE_BACKGROUND), as that work died with the program, whether or not a turn was under way. And each session
   that was mid-turn when Relay stopped its program gets a continue message once its turn was really running
   (Ruling 21): its window showed "esc to interrupt" just before the stop, or Claude had begun to answer its last
   prompt, both kept in the journal. A session gets one message at most, and where the rules below keep a cut-off
   turn from carrying on, none. Not a chat whose turn Charles stopped in Claude's apps, which
   its transcript says (Sessions.turn_open) with a mark older than the moment Relay began stopping its program,
   also kept: a mark from that stop, or from the program after it, isn't his. A turn stopped with a local Escape
   before Claude's first reply leaves no mark (a stop from Claude's apps does leave one), so one that shows neither
   isn't sent on, and Charles is told. One that had ended in an API
   error isn't either, and nothing is said, unless a usage limit stopped it (Ruling 28, Sessions.carry_on). Nor is
   one that had finished, though its Stop hook never reached Relay: Claude Code recorded it ending, even as Relay
   stopped it, or its window showed Claude idle at its prompt just before the stop. Nor one that was waiting for
   Charles, for an approval, a question or a plan to approve, which carrying on would go past: he's told instead
   (Sessions.kept_from_carrying). Whatever mode a turn ran in, it carries on otherwise (Ruling 36);
6. session.moved for each session, then one notice.

A relaunch runs the same journal with the current plan as the target, and nothing switches. For a change to
rc-settings.json everything stops and starts again where it is. For a new Claude Code release only the servers do,
with the chats they ran, which carry on in windows of their own: each chat window runs on, on the release it started
with, until its next resume (servers_only, Ruling 35).

A journal left unfinished, by a host that died or a command cut short, is finished by the daemon's next check of
its servers (recover). A session is never started again while its old program might be running, so one
conversation never has two writers.
"""
from __future__ import annotations

import logging
import time
from typing import Optional
import uuid

from Host import HostError
from Host.config import HostConfig
from Host.db import HostDB, LIVE_STATES, rest_state, set_state
from Host.ingest import CONTINUE, CONTINUE_BACKGROUND, full_windows, is_limited, limit_ends, number
from Host.locks import exclusive
from Host.notices import chat_list, chat_name
from Host.overlay import write_rc_settings
from Host.plans import Plans, plural
from Host.servers import Servers
from Host.sessions import IDLE_CLOSE_SECONDS, Sessions, carry_on, continue_id, kept_from_carrying, log_carry
from Host.transcripts import api_error, reply_began, turn_finished, turn_stopped, waits_for_charles

log = logging.getLogger("relay.host")

RELEASE_WAIT = 10.0  # how long a move waits for another program to let go of a chat it carries


def clock(ts: float) -> str:
    """3:40 PM, or Fri 3:40 PM when it's most of a day away."""
    pattern = "%a %-I:%M %p" if ts - time.time() > 20 * 3600 else "%-I:%M %p"
    return time.strftime(pattern, time.localtime(ts))


class Transfer:
    def __init__(self, db: HostDB, cfg: HostConfig, sessions: Sessions, plans: Plans,
                 servers: Optional[Servers] = None, sync=None):
        self.db = db
        self.cfg = cfg
        self.sessions = sessions
        self.plans = plans
        self.servers = servers
        # Ingest.poll, so the journal sees every hook already spooled: a turn that began a moment ago is mid-turn.
        self.sync = sync
        self.release_wait = RELEASE_WAIT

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

    def under_way(self) -> Optional[dict]:
        """The transfer under way, as its `transfer` events carry it, for a screen that connects while it runs
        (GET /v1/state): a move from the command line, say. None while none is."""
        for journal in self.unfinished():
            data = journal.get("data") or {}
            return {"id": journal["id"], "target": journal["target"], "phase": "started",
                    "reason": data.get("reason", "button"), "relaunch": bool(data.get("relaunch"))}
        return None

    # The transfer

    def _require_room(self, plan_id: str) -> None:
        """Refuse a plan the sessions couldn't carry on under (Plans.no_room), before anything stops: one signed out,
        one whose sign-in has expired, or one with no room."""
        row = self.plans.require(plan_id)
        why = self.plans.no_room(row)
        if why == "signed_out":
            raise HostError(f"{self._label(plan_id)} is signed out.", 409)
        if why == "expired":
            raise HostError(f"{self._label(plan_id)}'s sign-in expired. Sign in again first.", 409)
        if why == "limited":
            until = self._room_at(row)
            when = f"until {clock(until)}" if until else "right now"
            raise HostError(f"{self._label(plan_id)} has no room {when}.", 409)

    @staticmethod
    def _room_at(row: dict) -> Optional[float]:
        """When a limited plan has room again: once the last of what makes it full has ended (Host.ingest.limit_ends).
        None when Claude Code didn't say when a window resets."""
        times = limit_ends(row.get("usage"), time.time())
        return max(times) if times and all(number(t) for t in times) else None

    def begin(self, target: str, relaunch: bool = False, reason: str = "button", servers_only: bool = False,
              version: Optional[str] = None) -> dict:
        """Step 1: write the journal and announce the transfer. finish() does the rest. A relaunch is the same
        journal with the current plan as its target: everything stops and starts again where it is, and as nothing
        moves, the plan's room isn't checked. With `servers_only` the journal takes only the chats a server runs, as
        the servers alone stop and start again: each chat window runs on as it is. `version` is the Claude Code a
        relaunch starts them on, which its notice names."""
        if not relaunch:
            self._require_room(target)
        if self.sync is not None:
            try:
                self.sync()
            except Exception:
                log.exception("transfer: catching up on the spool failed; the journal uses what's stored")
        with exclusive(self.cfg):
            source = self.plans.current()
            if relaunch and source != target:  # a move came first: a relaunch never moves anything
                raise HostError(f"{self._label(target)} isn't the current plan.", 409)
            if source == target and not relaunch:
                raise HostError(f"{self._label(target)} is already the current plan.", 409)
            self.sessions.park_ended_in_apps()  # a chat ended in Claude's apps is never carried, however recent
            self._rest_ended()  # nor one its server ended for them a moment ago, which serves on
            now = time.time()
            entries = []
            windows = self.sessions.tmux.windows()  # listed once: hundreds of chats rest, each with nothing running
            for row in self.db.rows("sessions", "archived = 0" + (" AND remote = 'server'" if servers_only else ""),
                                    order="created"):
                # A chat at rest has a program only in a window of its own or under the pid Relay recorded for it.
                at_rest = row.get("state") not in LIVE_STATES
                if at_rest and not ((row.get("pid") or row["id"] in windows) and self.sessions.running(row)):
                    continue   # a chat that has ended stays on disk, under the plan it ran on
                entry = {"id": row["id"], "state": row.get("state"), "plan": row.get("plan"),
                         "midTurn": self.sessions.turn_open(row),
                         # Already running on the target: nothing to move, unless everything starts again.
                         "stay": row.get("plan") == target and not relaunch, "remote": row.get("remote"),
                         # Its program stops either way; it comes back on the target while it's still open, with a
                         # prompt or a reply in the last three days.
                         "carry": now - (row.get("last_activity") or 0) <= IDLE_CLOSE_SECONDS}
                self._read_wait(entry, row)
                entries.append(entry)
            tid = "tr_" + uuid.uuid4().hex[:12]
            try:
                binary = self.cfg.claude()  # which a pin waiting to go out reads, once this has finished (Host.updater)
            except Exception:
                binary = None
            with self.db.transaction():
                if self.unfinished():
                    raise HostError("A transfer is already running.", 409)
                self.db.upsert("transfers", {"id": tid, "target": target, "phase": "started", "started": time.time(),
                                             "finished": None,
                                             "data": {"from": source, "relaunch": relaunch, "reason": reason,
                                                      "binary": binary, "version": version, "sessions": entries}})
                self.db.add_event(None, "transfer", {"id": tid, "target": target, "phase": "started",
                                                     "reason": reason, "relaunch": relaunch})
        log.info("transfer %s: %s %s, %d sessions", tid, "relaunch on" if relaunch else "to", target, len(entries))
        return {"id": tid, "target": target, "phase": "started"}

    def _rest_ended(self) -> None:
        """Rest, with no wait, each chat its server ended for Claude's apps a moment ago and that serves on
        (Sessions.rest_ended), as the daemon does: not while another thread stops or starts a server, as a server
        that stops ends its chats first, and where those go is that stop's to say (HostApp.rest_ended)."""
        lock = self.servers.lock if self.servers is not None else None
        if lock is not None and not lock.acquire(blocking=False):
            return
        try:
            self.sessions.rest_ended(wait=0.0)
        finally:
            if lock is not None:
                lock.release()

    def run(self, target: str) -> dict:
        return self.finish(self.begin(target)["id"])

    def relaunch(self, reason: str = "update", servers_only: bool = False, version: Optional[str] = None) -> dict:
        """Stop the servers and every chat, and start them again on the current plan: the journal of a move, with no
        switch. For a new Claude Code release ("update"), or a change to rc-settings.json ("settings"), which the
        programs only take up once they start again. With `servers_only`, as a release alone needs, only the servers
        stop and start again, with the chats they ran, which carry on in windows of their own (Ruling 35). Its notice
        names the `version` it starts them on."""
        current = self.plans.current()
        if current is None:
            raise HostError("Add a plan first: python3 -m Host plans add <id> <label>.", 409)
        return self.finish(self.begin(current, relaunch=True, reason=reason, servers_only=servers_only,
                                      version=version)["id"])

    def recover(self) -> list:
        """Finish every journal a host that died left unfinished."""
        return [self.finish(journal["id"]) for journal in self.unfinished()]

    def finish(self, tid: str) -> dict:
        """Steps 2 to 6. Safe to run again on the same journal: each session's progress is in it. The mini's programs
        are listed once for the chats it brings back, at the first look, after every stop (Sessions.one_listing)."""
        with exclusive(self.cfg), self.sessions.one_listing():
            journal = self.db.get("transfers", tid)
            if journal is None:
                raise HostError(f"There's no transfer {tid}.", 404)
            data, target = journal["data"], journal["target"]
            source = data.get("from")
            if journal.get("finished"):
                return self._result(tid, target, journal.get("phase"), data)
            entries, relaunch = data["sessions"], bool(data.get("relaunch"))

            self._save(tid, data, "stopping")
            if "stoppingAt" not in data:  # once: a stop mark on a chat counts only if it's older (turn_stopped)
                data["stoppingAt"] = time.time()
                self._save(tid, data)
            if "serverTurnsRead" not in data:  # once, before the servers stop: their stop marks and ends its chats
                for entry in entries:  # where each server's chat stood by its hooks as its server stops
                    row = self.db.get("sessions", entry["id"]) if entry.get("remote") == "server" else None
                    if row is not None and not entry.get("stay"):
                        entry["midTurn"] = self.sessions.turn_open(row)
                        entry["errored"] = row.get("state") == "error"
                        entry["state"] = row.get("state")
                        entry["background"] = bool(self.sessions.background(row))
                        self._read_wait(entry, row)
                data["serverTurnsRead"] = True
                self._save(tid, data)
            if "stuckServers" not in data:  # once: a second run would stop the target's servers too
                data["stuckServers"] = self.servers.stop_all() if self.servers is not None else []
                self._save(tid, data)
                if data["stuckServers"]:
                    log.warning("transfer %s: the servers for %s wouldn't stop", tid, ", ".join(data["stuckServers"]))
            for entry in entries:
                if entry.get("stopped") or entry.get("stay") or entry.get("failed"):
                    continue
                row = self.db.get("sessions", entry["id"])
                if row is None:
                    entry["failed"] = "The session is gone."
                    self._save(tid, data)
                    continue
                if entry.get("remote") == "server":
                    # It ran inside its folder's server, so it ended with the servers, unless one still runs. A
                    # window of Relay's own that it was taken up from goes too (Sessions.yield_window).
                    if row.get("pid") and not self.sessions.yield_window(row):
                        entry["failed"] = "Its old program is still running."
                        self._save(tid, data)
                        continue
                    if data["stuckServers"]:
                        if entry.get("carry"):
                            entry["failed"] = "Its server wouldn't stop."
                            self._save(tid, data)
                            continue
                    elif row.get("state") in LIVE_STATES:
                        set_state(self.db, entry["id"], rest_state(row.get("state")))  # as if its hooks said so
                else:
                    if "stoppingAt" not in entry:  # once, before its program is told to stop
                        if self.sessions.running(row):  # where its turn stands, by its hooks and on its screen
                            entry["midTurn"] = self.sessions.turn_open(row)
                            entry["errored"] = row.get("state") == "error"
                            entry["state"] = row.get("state")
                            entry["background"] = bool(self.sessions.background(row))
                            self._read_wait(entry, row)
                            shown = self.sessions.turn_on_screen(entry["id"]) if entry["midTurn"] else None
                            entry["underWay"], entry["idle"] = shown == "running", shown == "idle"
                        entry["stoppingAt"] = time.time()
                        self._save(tid, data)
                    if not self.sessions.stop(entry["id"], cause="restart" if relaunch else "move"):
                        entry["failed"] = "Its program wouldn't stop."
                        self._save(tid, data)
                        continue
                entry["stopped"] = True
                self._save(tid, data)

            self._save(tid, data, "switching")
            write_rc_settings(self.cfg)  # a server keeps the file's hash from its start: it changes while none runs
            self.plans.set_current(target)
            if self.servers is not None:
                self.servers.start_all(target)  # a server already running under the target is kept

            self._save(tid, data, "resuming")
            release_by = time.monotonic() + self.release_wait
            for entry in entries:
                if entry.get("resumed") or entry.get("stay") or entry.get("failed"):
                    continue
                if not entry.get("carry"):
                    continue  # quiet for longer than a chat window stays open: it stays on disk
                row = self.db.get("sessions", entry["id"])
                if row.get("remote") != "server" and self.sessions.running(row):  # a server's chat stopped with it
                    if row.get("plan") != target:
                        entry["failed"] = "Its old program is still running."
                        self._save(tid, data)
                        continue
                    # The new program started just before the host died: it's the target's already.
                else:
                    held = self.sessions.still_held(row, release_by)
                    if held:  # it's never started on top of another program
                        entry["failed"] = held
                        self._save(tid, data)
                        continue
                    # Its old program is gone: what it wrote, for one the stop cut something off in.
                    if (entry.get("midTurn") or entry.get("background")) and "replied" not in entry:
                        entry["replied"] = reply_began(row.get("transcript"))
                        entry["apiError"] = api_error(row.get("transcript"))
                        self._read_wait(entry, row, stopped=True)
                        self._save(tid, data)
                    try:
                        self.sessions.resume_remote(entry["id"], target)
                    except HostError as error:
                        entry["failed"] = str(error)
                        self._save(tid, data)
                        continue
                entry["resumed"] = True
                self._save(tid, data)

            self._save(tid, data, "continuing")
            cause = "restart" if relaunch else "move"
            for entry in entries:
                # Only a chat the stop cut something off in: a turn under way, or work running in the background.
                if not (entry.get("resumed") and (entry.get("midTurn") or entry.get("background"))):
                    continue
                row = self.db.get("sessions", entry["id"]) or {"id": entry["id"]}  # a notice names it at least
                transcript = row.get("transcript")
                # Charles stopped it after the journal was written and before Relay stopped it, or its turn ended
                # before its program did: no turn of his is open. A stop mark that stop, or the program after it,
                # wrote isn't his; a turn's own records of ending count whenever they came (turn_finished).
                stopped = turn_stopped(transcript, entry.get("stoppingAt", data.get("stoppingAt")))
                if entry.get("midTurn") and (stopped or turn_finished(transcript)):
                    entry["midTurn"] = False
                    self._save(tid, data)
                if stopped or entry.get("told"):
                    continue  # nothing is sent to a chat whose last turn he stopped, nor to one kept back before
                if not (entry.get("midTurn") or entry.get("background")):
                    continue  # its turn was over, and nothing ran on in the background
                error = entry["apiError"] if "apiError" in entry else api_error(transcript)
                if entry.get("midTurn"):
                    carry = carry_on(entry["errored"] if "errored" in entry else entry.get("state") == "error", error,
                                     bool(entry.get("underWay")),
                                     entry["replied"] if "replied" in entry else reply_began(transcript),
                                     bool(entry.get("idle")))
                else:  # only its background work stopped: one an error ended is left as it is, but for a usage limit
                    carry = True if error in (None, "rate_limit") else None
                kept = kept_from_carrying(entry.get("state"),
                                          entry["asking"] if "asking" in entry else waits_for_charles(transcript))
                if entry.get("midTurn"):
                    log_carry(entry["id"], cause, carry, bool(carry) and kept)
                else:
                    log.info("%s's background work stopped with the %s: %s", entry["id"], cause,
                             "an API error had ended its last turn, so nothing is sent" if not carry else
                             "Claude waits for Charles, who's told" if kept else "Relay asks Claude to restart it")
                if not carry or kept:
                    if carry is not None and not entry.get("told"):
                        with self.db.transaction():  # told once, however often the journal is finished
                            if carry:
                                self.sessions.tell_kept(row, cause)
                            else:
                                self.sessions.tell_unanswered(row, cause)
                            entry["told"] = True
                            self._save(tid, data)
                    continue
                self.sessions.queue_continue(entry["id"], continue_id(tid, entry["id"]),
                                             CONTINUE_BACKGROUND if entry.get("background") else CONTINUE)
                if entry.get("background"):
                    entry["restarting"] = True  # the notice says Relay is asking, not that its work stopped
                    self._save(tid, data)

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
            phase = "failed" if failed else "done"
            # One write: a screen sees the transfer's notice, its end and the journal finished together, or none of
            # them, and the journal stays open for a host that dies here to finish.
            with self.db.transaction():
                if not data.get("announced"):
                    text = self._notice(source, target, entries, relaunch, data.get("reason"), data.get("version"))
                    # A warning stays until Charles dismisses it: one that says work stopped, or that chats moved to
                    # new sessions, must not leave the panel before he reads it, as an info notice does in seconds.
                    lasting = failed or self._left(entries) or (relaunch and self._new_sessions(entries))
                    self.db.notice(text, "warn" if lasting else "info")
                    data["announced"] = True
                if failed and not relaunch:  # a move was cut short by the plan it went to
                    self.plans.cool(target)
                self._save(tid, data, phase, finished=True)
                self.db.add_event(None, "transfer", {"id": tid, "target": target, "phase": phase,
                                                     "reason": data.get("reason", "button"), "relaunch": relaunch})
            log.info("transfer %s: %s, %d failed", tid, phase, len(failed))
            return self._result(tid, target, phase, data)

    @staticmethod
    def _read_wait(entry: dict, row: dict, stopped: bool = False) -> None:
        """Note, in the entry of a chat mid-turn or with background work, whether its transcript shows Claude waiting
        for Charles (Sessions.kept_from_carrying): as the move begins, just before its program stops, and once it's
        gone. A turn a background notice began runs no hook, so a chat whose hooks say idle can be waiting too. Once
        it's gone (`stopped`), what was read before counts too: a stop can refuse the question the turn waited on, as
        Claude Code does a tool call it interrupts, and the transcript then no longer shows the wait."""
        if not (entry.get("midTurn") or entry.get("background")):
            return
        entry["asking"] = waits_for_charles(row.get("transcript")) or (stopped and bool(entry.get("asking")))

    @staticmethod
    def _result(tid: str, target: str, phase: Optional[str], data: dict) -> dict:
        entries = data.get("sessions", [])
        return {"id": tid, "target": target, "phase": phase,
                "moved": [e["id"] for e in entries if e.get("moved")],
                "failed": [e["id"] for e in entries if e.get("failed")]}

    def _reset(self, plan_id: Optional[str]) -> Optional[float]:
        """When a limited plan's windows at 100% reset, from Claude Code's own numbers only. Only for a plan that's
        full (Host.ingest.is_limited): a status line's 100% alone names no reset (Ruling 38)."""
        row = self.plans.get(plan_id) if plan_id else None
        usage, now = (row or {}).get("usage"), time.time()
        if not is_limited(usage, now):
            return None
        resets = [w["resetsAt"] for w in full_windows(usage, now) if number(w.get("resetsAt"))]
        return max(resets) if resets else None

    @staticmethod
    def _cut(entries: list) -> list:
        """The entries whose chat's background work the stop cut: it died with the program, and doesn't come back."""
        return [e for e in entries if e.get("background") and e.get("stopped")]

    @classmethod
    def _left(cls, entries: list) -> list:
        """The entries of _cut that Relay doesn't ask Claude to restart, so their work stays stopped."""
        return [e for e in cls._cut(entries) if not e.get("restarting")]

    @staticmethod
    def _new_sessions(entries: list) -> list:
        """The entries of a server's chats that came back in windows of their own: each is a new session in Claude's
        apps, under the same name, as a server's stop ends its chats, and Claude's apps show the old one as archived."""
        return [e for e in entries if e.get("remote") == "server" and e.get("resumed") and not e.get("failed")]

    def _names(self, entries: list) -> str:
        """The entries' chats named as a sentence lists them, as Claude's apps title them (chat_list)."""
        return chat_list([chat_name(self.db.get("sessions", e["id"]) or {"id": e["id"]}) for e in entries])

    def _notice(self, source: Optional[str], target: str, entries: list, relaunch: bool = False,
                reason: Optional[str] = None, version: Optional[str] = None) -> str:
        restarting = [e for e in self._cut(entries) if e.get("restarting")]  # Relay asks Claude there to restart it
        left = self._left(entries)
        if relaunch:  # "Restarted Claude Code 2.1.340 on Work.", naming the release it went to when there's one
            text, verb = f"Restarted Claude Code {version + ' ' if version else ''}on {self._label(target)}", "restart"
            if reason == "settings":
                text += " for a settings change"
            text += "."
            moved = self._new_sessions(entries)
            if moved:  # where each server's chat went, so an archived session in Claude's apps is no surprise
                one = len(moved) == 1
                text += (f" {self._names(moved)} {'continues' if one else 'continue'} in "
                         f"{'a new session' if one else 'new sessions'} with the same "
                         f"{'name' if one else 'names'}, and Claude shows the old {'one' if one else 'ones'} as "
                         "archived.")
            # Work is cut only when Charles chose Restart now, or by a settings change he asked for.
            if restarting:
                text += (f" The restart stopped background work in {self._names(restarting)}, so Relay is asking "
                         "Claude there to restart it.")
            if left:
                also = "also " if restarting else ""
                text += (f" The restart {also}stopped background work in {self._names(left)}. Ask Claude there to "
                         "start it again if you still want it.")
        else:
            text, verb = f"Moved to {self._label(target)}", "move"
            if left:  # a move's Charles's call, so it isn't refused for this, and it names each chat whose work it cut
                text += " and stopped background work in " + self._names(left)
            if restarting:
                text += f" · asking {self._names(restarting)} to restart the background work the move stopped"
        if not relaunch:
            reset = self._reset(source)
            if reset:
                text += f" · {self._label(source)} resets {clock(reset)}"
        failed = [e for e in entries if e.get("failed")]
        if failed:  # named, as no screen lists the chats: "gleam: Fix the login screen and 1 other couldn't move: …"
            text += f"{' ' if relaunch else ' · '}{self._named(failed)} couldn't {verb}: {failed[0]['failed']}"
        return text

    def _named(self, entries: list) -> str:
        """The first of the entries' chats by name, and how many more: "gleam: Fix the login screen and 1 other"."""
        first = chat_name(self.db.get("sessions", entries[0]["id"]) or {"id": entries[0]["id"]})
        others = len(entries) - 1
        return first + (f" and {plural(others, 'other')}" if others else "")
