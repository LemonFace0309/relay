"""Sessions: the chats Relay runs on the mini, and the continue messages it pastes into them.

Every session is a Remote Control chat. One a server started runs inside that server. Relay brings one back, after a
move, a restart or by hand, with `claude --resume <id> --remote-control` in bypass, with the Remote Control settings,
under the current plan, in a window of its own in Relay's tmux server, named after its ID. That window closes after
three days without a prompt or a reply. When a chat's program ends without Charles ending it, in a crash or a restart
of the mini, the chat comes back while it's still open, with a prompt or a reply in the last three days, and a turn
it was cut off in carries on, once Claude had begun to answer it. Before any program starts for a chat, Relay
confirms the last one is gone by its pid and start time, and that no other program has the conversation open, so one
conversation never has two writers. A chat window whose Remote Control doesn't come on is stopped with the reason,
and nothing is typed into one before it does, or while Claude Code is asking something there. A chat that starts under
an account that doesn't own it is copied to that account first, and carries on in the copy (Host.accounts). Relay's
continue message is pasted only into an idle chat, once, and counts as delivered when Claude Code's own
UserPromptSubmit hook reports it; when that report doesn't come, the transcript is checked, and Charles is told rather
than the message sent again. A chat window a usage limit stopped gets it too, once the limit has reset
(continue_after_limits).
"""
from __future__ import annotations

from contextlib import contextmanager
import logging
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import threading
import time
from typing import Iterator, Optional
import uuid

from Contracts.tmux_session import TmuxError
from Host import HostError, accounts, notices, processes
from Host.config import HostConfig
from Host.db import HostDB, LIVE_SQL, LIVE_STATES, MID_TURN, rest_state, set_state
from Host.folders import Folders, folder_of
from Host.ingest import CONTINUE, CONTINUE_BACKGROUND, CONTINUES
from Host.titles import custom_title, readable_title
from Host.locks import exclusive
from Host.overlay import approvals, write_rc_settings
from Host.plans import Plans, claude_command
from Host.screen import (ENABLE_ASK, NOTICE_EVERY, REMOTE_ACTIVE, asking, closing_notice, escape_closes, prompt_up,
                         turn_under_way, typed_in_box)
from Host.servers import END_WAIT, STOP_GRACE
from Host.tmux import HostTmux
from Host.transcripts import (api_error, asked_since, background_work, ended_in_apps, first_prompt, limit_resets,
                              limit_stop, remote_said, reply_began, transcript_has, turn_finished, turn_stopped,
                              unanswered_since, waits_for_charles)

log = logging.getLogger("relay.host")

REMOTE_PERMISSION = "bypassPermissions"  # every Remote Control chat, as Charles chose, unless its Mac asks
# The modes a chat brought back on a Mac that asks keeps, as Claude's apps started it. Claude Code's hooks call Manual
# "default", which --permission-mode doesn't take, so that one, bypass and any other come back in Manual.
ASKING_MODES = ("acceptEdits", "auto", "manual", "plan", "dontAsk")


def resume_mode(approvals: str, recorded: Optional[str]) -> str:
    """The mode a chat Relay brings back runs in: bypass, unless its Mac asks (Host.settings); then the mode it last
    ran in, as Claude's apps chose it, or Manual."""
    if approvals == "bypass":
        return REMOTE_PERMISSION
    return recorded if recorded in ASKING_MODES else "manual"
SETTLE_SECONDS = 1.0     # a session that just went idle gets this long before a paste (contract C1)
CONFIRM_SECONDS = 20.0   # how long a pasted prompt waits for UserPromptSubmit before the transcript is checked
IDLE_CLOSE_SECONDS = 3 * 86400  # a chat with no prompt or reply for this long is closed, and nothing brings it back
REVIVE_AGAIN_SECONDS = 5 * 60   # one that ends again this soon after coming back waits, so it can't loop
REVIVE_GRACE = 90.0             # how long a server started again has to bring back its own chats before Relay does
REVIVE_UNSERVED = 300.0         # how long a folder's chats wait for a server that serves before they come back
# How long a server's chat that ended, told to, while its own server still ran waits for that server to go before it
# rests (rest_ended). A server that's stopping ends its chats first and exits: 2.1.332 did a second or two later on the
# mini, and 2.1.330 gives a chat that won't end 30 s at most, which Relay allows a server it stops STOP_GRACE and then
# END_WAIT. A server still running as it was after that ended the chat for Claude's apps, where Charles ended or
# archived it. A move or a restart decides such a chat at once, before its journal (Transfer.begin).
ENDED_WAIT = STOP_GRACE + END_WAIT
WAITING_SECONDS = 24 * 3600     # how long a screen that connects later is shown a warning it missed
# The setting that names the warning asking Charles whether to restart now, {"seq", "key"} (HostApp._ask): shown to a
# screen that connects however long the restart has waited, as it's the only way Charles is asked.
RESTART_ASKED = "restart_asked"
HELD = "This conversation is open in another program on the mini. Close it there first."
UNLISTED = -1  # holder() when the mini's programs can't be listed: not a pid, but held all the same
UNCHECKED = ("Relay couldn't check whether another program on the mini has this conversation open. Try again in a "
             "moment.")
# Why a resume by hand waits: started now, the chat would run where the journal doesn't know it, on the plan before.
MOVING = "A move, or a restart of Claude Code, is under way. Try again once it's done."
# Why a chat isn't started: `--resume` has nothing to bring back, and `--session-id` would start an empty conversation.
NO_TRANSCRIPT = "Relay can't find this conversation's transcript, so it couldn't bring it back."
PENDING = ("queued", "sent")  # a continue message not yet delivered, nor failed
RC_WAIT = 60.0  # how long a chat window has to show Remote Control active before it's stopped as unreachable
COPY_WAIT = 60.0  # how long Claude Code has to copy a chat to the account it starts under, over every try (accounts)
# Claude Code shows a closing notice (Host.screen closing_notice) as a program starts and for about 60 seconds after, so
# only a window that started this recently is looked at (close_notices): a long-running chat can't show one, and a
# pass over every window would spawn tmux for each, all the time.
NOTICE_WINDOW = 180.0
NOTICE_PASS = 2.0  # how often close_notices looks at all
DIALOG_HOLD = 120.0  # how long after a chat window starts a continue message waits for Claude's prompt
# How long after the reset Claude Code named Relay carries on a chat window a usage limit stopped
# (continue_after_limits): Claude Code 2.1.337's own continue, which it sends some chats 30 to 90 s after a reset,
# goes first.
LIMIT_GRACE = 180.0
# A usage limit that resets further out than this from the stop leaves its chat for Charles: a plan's week, say, which
# a move to a plan with room carries on at once (carry_on).
LIMIT_HORIZON = 6 * 3600.0
# How long a server's chat whose last prompt has nothing after it counts as Claude still at its first think. Claude
# Code records a block only once it's whole, so a long think writes nothing for minutes; a quarter of an hour without
# a block is far past one, and the turn is one stopped before Claude's first reply. A stop from Claude's apps marks
# even that one (2.1.332, the mini), so this is for what doesn't: a turn that ended unrecorded, say.
FIRST_THINK = 15 * 60.0
ENDED_IN_APPS = "it was ended or archived in Claude's apps (code 4090)"  # why a chat window parks, as the log says it


def continue_id(transfer_id: str, session_id: str) -> str:
    """The continue message's prompt ID for a session a transfer carried, the same however often its journal is
    finished, so it's queued once."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"relay-continue:{transfer_id}:{session_id}"))


def limit_continue_id(session_id: str, stop: str) -> str:
    """The continue message's prompt ID for a chat window a usage limit stopped, from the ID of Claude Code's record of
    the stop (Host.transcripts.limit_stop), so each stop is carried on once (continue_after_limits)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"relay-limit-continue:{session_id}:{stop}"))


def carry_on(errored: bool, error: Optional[str], under_way: bool, replied: bool,
             idle: bool = False) -> Optional[bool]:
    """Whether a turn its program's stop cut off carries on: True sends the continue message, False tells Charles, and
    None says nothing: Rulings 21 and 28 (.superpowers/sdd/2026-11-26-relay-on-remote-control/progress.md)."""
    if errored or error is not None:
        return True if error == "rate_limit" else None
    if idle:
        return None if replied else False
    return bool(under_way or replied)


def kept_from_carrying(state: Optional[str], asking: bool = False) -> bool:
    """Whether a cut-off turn mustn't carry on: it was waiting for Charles, on a question or a plan to approve
    (`asking`), or on an approval an earlier Relay held (needs_you). Otherwise it carries on whatever mode it ran in,
    in the bypass Relay brings every chat back in: Rulings 34 and 36
    (.superpowers/sdd/2026-11-26-relay-on-remote-control/progress.md)."""
    return state == "needs_you" or asking


# What cut a turn off, as Relay Host's log says it (log_carry).
_AFTER = {"end": "after its program ended", "move": "after the move", "restart": "after the restart"}


def log_carry(sid: str, cause: str, carry: Optional[bool], kept: bool) -> None:
    """Say in Relay Host's log what became of a turn its program's stop cut off, and why (carry_on,
    kept_from_carrying): the continue message, a notice, or neither. `cause` is "move", "restart", or "end" for a
    program that ended on its own."""
    after = _AFTER[cause]
    if carry and not kept:
        log.info("%s carries its cut-off turn on %s: Claude had begun to answer, so Relay sends its continue message",
                 sid, after)
    elif kept:
        log.info("%s's cut-off turn doesn't carry on %s: Claude was waiting for Charles, who's told", sid, after)
    elif carry is False:
        log.info("%s's cut-off turn doesn't carry on %s: Claude hadn't begun to answer, so Charles is told", sid,
                 after)
    else:
        log.info("%s's cut-off turn doesn't carry on %s: an API error had ended it, so nothing is said", sid, after)


def chat_args(conversation: str, settings: Path, effort: Optional[str] = None, new: bool = False,
              name: Optional[str] = None, model: Optional[str] = None, mode: str = REMOTE_PERMISSION) -> list:
    """claude's arguments for a Remote Control chat as Relay starts one (_launch): the conversation resumed, with Remote
    Control on, in bypass with the settings, at the effort it last ran with, which Claude Code doesn't keep. A resumed
    conversation keeps the model Claude Code saved with it. Relay's release check starts its own chats with these too
    (Host.release_check), so what it tests is what Relay runs: one `new`, begun with that ID and `name`, in another
    `mode`, as Claude's apps can start one, and each on a `model` of the check's.

    A `name` goes to --remote-control, so the session in Claude's apps carries it, and to --name, for the prompt box and
    the resume picker. --remote-control's value is optional, and Claude Code reads a next argument that starts with "-"
    as a flag, so a name that does is joined with "=", which makes it the value whatever it says."""
    args = ["--session-id" if new else "--resume", conversation]
    if name and name.startswith("-"):
        args += [f"--remote-control={name}", "--name", name]
    elif name:
        args += ["--remote-control", name, "--name", name]
    else:
        args.append("--remote-control")
    args += ["--permission-mode", mode, "--settings", str(settings)]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    return args


TITLE_LENGTH = 60  # the most characters of a chat's first prompt that name it in Claude's apps


def chat_name(row: dict) -> Optional[str]:
    """What Relay names a chat it brings back, so Claude's apps list it as itself: its own title, which Claude Code keeps
    in custom-title.json beside the transcript's name; else Relay's stored title (the first prompt, without the file mentions Claude's apps put at its start), on one line and
    cut at a word to TITLE_LENGTH characters with "…" when cut; None for a chat with neither."""
    transcript = row.get("transcript")
    custom = custom_title(transcript)
    if custom:
        return custom
    title = " ".join(readable_title(str(row.get("title") or "")).split())
    if not title:  # none stored, or one cut off inside a file's mention: the chat's first prompt, if its transcript has it
        title = " ".join(readable_title(first_prompt(transcript)).split())
    if len(title) <= TITLE_LENGTH:
        return title or None
    room = title[:TITLE_LENGTH - 1]  # leaves room for the "…"
    cut = room.rsplit(" ", 1)[0] if title[TITLE_LENGTH - 1] != " " and " " in room else room
    return cut.rstrip() + "\u2026"


def background_since(row: dict) -> float:
    """When the chat's program started, as far as its background work goes (Sessions.background): only what that
    program ran still runs. A chat window's started when Relay started it, a server's chat's at its last SessionStart.
    A chat with neither gets when Relay took it up (`created`): one Relay first took up at a compaction's
    SessionStart, which doesn't say when its program started. Any program after that one would have sent a
    SessionStart of its own, so `created` is never older than the chat's program, and nothing an earlier program left
    unfinished counts, though what that program started before Relay heard of it doesn't either. (Or a row from before
    Relay noted these, which its next SessionStart fills.) 0 only for a row with no time at all, which Relay never
    makes."""
    start = (row.get("launched") or row.get("last_start")) if row.get("remote") == "window" else row.get("last_start")
    return start or row.get("created") or 0.0


class Sessions:
    def __init__(self, db: HostDB, cfg: HostConfig, tmux: Optional[HostTmux] = None, plans: Optional[Plans] = None,
                 sync=None):
        self.db = db
        self.cfg = cfg
        self.tmux = tmux or HostTmux(cfg)
        self.plans = plans or Plans(db, cfg, self.tmux)
        # Ingest.poll, so the reaper reads the hooks already spooled before it decides a program crashed.
        self.sync = sync
        self.settle = SETTLE_SECONDS
        self.confirm_seconds = CONFIRM_SECONDS
        self.rc_wait = RC_WAIT
        self.copy_wait = COPY_WAIT
        self.dialog_hold = DIALOG_HOLD
        # Chats whose window wouldn't give way to the program that took them up, which Charles has been told of.
        self._unyielded: set = set()
        # The start of each chat window whose "Enable Remote Control?" Relay answered (_enable): once for each start.
        self._enabled: dict = {}
        # When Escape last closed a notice Claude Code closes itself in each chat window (_close_notice).
        self._noticed: dict = {}  # window -> (its start, when Escape last closed one, how many times)
        self._notice_pass = float("-inf")  # when close_notices last looked (time.monotonic)
        # A pass over many chats on this thread, and the mini's programs as it listed them (one_listing).
        self._pass = threading.local()
        # Each chat window's transcript, as Relay last read it with no word of its chat ended in Claude's apps, and its
        # program's start then: one that hasn't changed since isn't read again (_ended_in_apps).
        self._unended: dict = {}
        # Each chat window a usage limit stopped: its transcript as Relay last read it, and the stop (_limit_stop).
        self._limits: dict = {}

    # Rows

    def require(self, sid: str) -> dict:
        row = self.db.get("sessions", sid) if isinstance(sid, str) else None
        if row is None:
            raise HostError(f"There's no session {sid}.", 404)
        return row

    def continues(self, sid: str, statuses: tuple = PENDING, order: str = "") -> list:
        """The chat's continue messages in these statuses: those still to go in (PENDING), or only those queued."""
        listed = ", ".join(f"'{status}'" for status in statuses)
        status = f"status = {listed}" if len(statuses) == 1 else f"status IN ({listed})"
        return self.db.rows("prompts", f"session = ? AND {status} AND text IN (?, ?)", (sid, *CONTINUES), order=order)

    @staticmethod
    def claude_id(row: dict) -> str:
        """The conversation's own ID: its transcript's name, which a /clear moves on from the session's."""
        transcript = row.get("transcript")
        return Path(transcript).stem if transcript else row["id"]

    def holder(self, claude_id: str) -> Optional[int]:
        """The pid of another program on the mini that has this conversation open, if one does: a claude whose
        arguments name it, as `--resume <id>` or `--session-id=<id>` do. The program itself is claude, or a script of
        that name an interpreter runs; a shell or a search that only mentions the ID doesn't count. When the mini's
        programs can't be listed, Relay can't tell that nobody has it, so it counts as held: UNLISTED."""
        try:
            listed = self._programs()
        except processes.Unlisted as error:
            log.warning("couldn't list the mini's programs to see who has %s open: %s", claude_id, error)
            return UNLISTED
        for found in listed:
            if claude_id not in found.args:  # then no word of its arguments names it
                continue
            words = found.args.split()
            program = " ".join(words[:2]).lower()  # a path to claude can have a space in it, as Application Support
            named = any(word == claude_id or word.endswith("=" + claude_id) for word in words)
            if named and "claude" in program and found.pid != os.getpid():
                return found.pid
        return None

    def still_held(self, row: dict, until: float) -> Optional[str]:
        """Why the conversation can't start yet: another program on the mini has it open, or Relay couldn't list the
        mini's programs to see. None once no other program has it, waiting until `until` (time.monotonic) for one
        that's still finishing to let it go."""
        claude_id = self.claude_id(row)
        while True:
            pid = self.holder(claude_id)
            if pid is None:
                return None
            if time.monotonic() >= until:
                held = "a program Relay couldn't list" if pid == UNLISTED else f"pid {pid}: {processes.command(pid)}"
                log.warning("%s is still open in %s", row["id"], held[:300])
                return ("Relay couldn't check whether another program has it open." if pid == UNLISTED
                        else "Its old program is still running.")
            self._relist()  # the next look lists them afresh
            time.sleep(0.25)

    @contextmanager
    def one_listing(self) -> Iterator[None]:
        """One listing of the mini's programs for a pass over many chats on this thread (reap, revive, a move's
        resumes): each chat's holder reads it rather than listing them all again. It's listed afresh once Relay starts
        a program (_launch), or waits for one to let go (still_held), and the look just before a start never uses it
        (resume_remote). A pass inside another shares the outer one's."""
        if getattr(self._pass, "active", False):
            yield
            return
        self._pass.active, self._pass.listed = True, None
        try:
            yield
        finally:
            self._pass.active, self._pass.listed = False, None

    def _programs(self) -> list:
        """The mini's programs: as this thread's pass listed them (one_listing), else listed now. A listing that fails
        raises, and isn't kept: the next look tries again."""
        if not getattr(self._pass, "active", False):
            return processes.listing()
        if self._pass.listed is None:
            self._pass.listed = processes.listing()
        return self._pass.listed

    def _relist(self) -> None:
        """What this thread's pass listed is out of date: the next look lists the mini's programs afresh."""
        if getattr(self._pass, "active", False):
            self._pass.listed = None

    # Chats that wait for Charles

    def _wait_for_charles(self, sid: str, text: str) -> None:
        """The chat waits for Charles to bring it back by hand: he's told on every screen, and the notice stays noted
        on the chat, so a screen that connects later is told too (notices), until it runs again or he dismisses it."""
        with self.db.transaction():  # a screen's snapshot sees both or neither
            seq = self.db.notice(text, chat=sid)
            self.db.upsert("sessions", {"id": sid, "waiting": seq})

    def notices(self, now: Optional[float] = None) -> list:
        """The warnings of the last day that a screen connecting now is still to be shown, oldest first: GET
        /v1/state's `notices`, for a screen that wasn't connected when they came, as a Mac asleep at night misses a
        revival's. Each stays until Charles dismisses it, and one that says how to bring a chat back
        (_wait_for_charles) only while that chat still waits for him. Older ones are left to python3 -m Host ls, but
        for the one that asks whether to restart now (RESTART_ASKED), which stays while it waits for his answer."""
        since = (time.time() if now is None else now) - WAITING_SECONDS
        waits = {row["waiting"] for row in self.db.rows("sessions", "archived = 0 AND waiting IS NOT NULL")}
        asked = self.db.setting(RESTART_ASKED)
        keep = asked.get("seq") if isinstance(asked, dict) and isinstance(asked.get("seq"), int) else None
        return [event for event in self.db.warnings_since(since, keep)
                if not (event["data"] or {}).get("chat") or event["seq"] in waits]

    def dismiss(self, seq: int) -> None:
        """Charles dismissed a warning: no screen is shown it again, and a chat it was for no longer waits for him. A
        notice.dismissed event, stored in the same write, takes it off every screen that shows it now."""
        with self.db.transaction():
            if not self.db.dismiss_warning(seq):
                raise HostError("There's no such notice to dismiss.", 404)
            for row in self.db.rows("sessions", "waiting = ?", (int(seq),)):
                self.db.upsert("sessions", {"id": row["id"], "waiting": None})
            self.db.add_event(None, "notice.dismissed", {"seq": int(seq)})

    # Programs

    def resume(self, sid: str, plan: Optional[str] = None) -> None:
        """Bring a chat back by hand, as `python3 -m Host resume` does: in a window of its own with Remote Control,
        under the given plan or the current one. Refused while a program still runs for it, and while a move or a
        relaunch is under way, between its journal and its end: the journal, which carries what it moves, doesn't know
        the chat's new program, which would stay on the plan before."""
        with exclusive(self.cfg):
            row = self.require(sid)
            if row.get("archived"):
                raise HostError("This session is archived.", 409)
            if self._transfer_unfinished():
                raise HostError(MOVING, 409)
            if self.running(row):
                raise HostError("This session's program is still running.", 409)
            self.db.upsert("sessions", {"id": sid, "last_activity": time.time()})  # brought back by hand
            self.resume_remote(sid, plan or self.plans.current() or row.get("plan"))

    def resume_remote(self, sid: str, plan_id: str) -> None:
        """Bring a chat back in a window of its own under the plan, so it carries on in that account's Claude apps.
        The caller has made sure its old program is gone: a resume by hand, or a move once the servers stop. Any other
        program with the conversation open refuses it, so it never has two, and so does a listing of the mini's
        programs that fails, as Relay can't tell then. That look is the last before the start, so it lists them
        afresh, never from a pass's listing (one_listing): a program can take the conversation up after a pass
        listed them, as a server bringing its own chats back does."""
        with exclusive(self.cfg):
            row = self.require(sid)
            self._relist()
            holder = self.holder(self.claude_id(row))
            if holder == UNLISTED:
                raise HostError(UNCHECKED, 503)
            if holder:
                raise HostError(HELD, 409)
            self._launch(sid, plan_id)

    def _launch(self, sid: str, plan_id: str) -> None:
        row = self.require(sid)
        if not row.get("cwd"):
            raise HostError("Relay doesn't know which folder this conversation is in.", 409)
        if not Path(row["cwd"]).is_dir():  # tmux would start it in the home folder instead
            raise HostError(f"{row['cwd']} isn't a folder on the mini any more.", 409)
        if not row.get("transcript") or not Path(row["transcript"]).exists():  # never an empty conversation instead
            raise HostError(NO_TRANSCRIPT, 409)
        plan_dir = Path(self.plans.require(plan_id)["config"])
        self.tmux.ensure_server()  # refused for a command over SSH while Relay Host hasn't started it, before anything
        self.plans.trust(plan_dir, row["cwd"])
        name = chat_name(row)  # its own, read before a copy, which Claude Code names after the chat's first prompt
        row = self._carry_over(row, plan_id, plan_dir)
        args = chat_args(self.claude_id(row), self.cfg.rc_settings, effort=row.get("effort"),
                         name=name, mode=resume_mode(approvals(self.cfg), row.get("permission_mode")))
        if not self.cfg.rc_settings.exists():
            write_rc_settings(self.cfg)
        argv = claude_command(self.cfg, plan_dir, args, extra_env={"RELAY_SESSION": sid})
        # Starting, with this moment as `updated`, before the program runs: hooks from the program it replaces are
        # older than this, so ingest can tell them from the new program's.
        set_state(self.db, sid, "starting")
        launched = time.time()  # what Relay queues for this program from now on is this program's (settle_sent)
        self.db.upsert("sessions", {"id": sid, "plan": plan_id, "updated": launched, "launched": launched,
                                    "remote": "window", "rc_pending": launched, "ended": None})
        try:
            pid = self.tmux.open(sid, argv, Path(row["cwd"]))
        except (TmuxError, OSError) as error:
            set_state(self.db, sid, "stopped", error="start_failed")
            raise HostError(f"Couldn't start Claude Code for this session: {error}", 500) from error
        finally:
            self._relist()  # a program may have started: what a pass listed doesn't know it
        try:
            started = processes.started(pid) if pid else None
        except processes.Unlisted:
            started = None  # unknown: the program counts as running while its pid runs (_recorded_runs)
        self.db.upsert("sessions", {"id": sid, "pid": pid, "pid_start": started})

    def _carry_over(self, row: dict, plan_id: str, plan_dir: Path) -> dict:
        """The chat's row, its conversation copied to the plan's account first when that account doesn't own it, as
        Claude Code 2.1.339 asks (Host.accounts): its transcript is then the copy's, which it carries on in, and the
        original stays with the account it ran on. HostError when Claude Code didn't make the copy: the chat doesn't
        start, rather than wait behind Claude Code's question, where neither Charles nor Claude's apps can reach it."""
        needed = accounts.copy_needed(row.get("transcript"), plan_dir, moved=row.get("plan") != plan_id)
        if needed is False:
            return row
        sid, conversation = row["id"], self.claude_id(row)
        label = self.plans.require(plan_id).get("label") or f"Plan {plan_id}"
        command = lambda copy: claude_command(self.cfg, plan_dir, accounts.copy_args(conversation, copy))
        try:
            copy = accounts.make_copy(self.tmux, accounts.window(sid), command, plan_dir, Path(row["cwd"]),
                                      self.copy_wait, expected=needed is True)
        except accounts.Stuck as error:
            log.warning("copying %s to %s's account: %s", sid, label, error)
            raise HostError("Its old program is still running.", 409) from error
        except (accounts.CopyFailed, TmuxError, OSError) as error:
            log.warning("Claude Code didn't copy %s to %s's account: %s", sid, label, error)
            raise HostError(f"Claude Code didn't copy it to {label}'s account: {error}", 502) from error
        finally:
            self._relist()  # a program started and ended: what a pass listed doesn't know it
        if copy is None:
            log.info("%s wasn't asked about on %s, whose account owns it already, so it isn't copied", sid, label)
            return row
        self.db.upsert("sessions", {"id": sid, "transcript": accounts.transcript_in(plan_dir, copy)})
        log.info("%s belonged to another account, so Claude Code copied it to %s's, where it carries on as %s; the "
                 "original stays with the account it ran on", sid, label, copy)
        return self.require(sid)

    def running(self, row: dict) -> bool:
        """Whether a program runs for the session: its window's, or the one Relay recorded (same pid and start). A
        chat a Remote Control server started runs inside that server, out of Relay's sight, so its hooks say."""
        if row.get("remote") == "server":
            return row.get("state") in LIVE_STATES
        if self.tmux.alive(row["id"]):
            return True
        return self._recorded_runs(row) is not False

    @staticmethod
    def _recorded_runs(row: dict) -> Optional[bool]:
        """Whether the program Relay recorded for the session still runs, by its pid and start time: True, False, or
        None when Relay can't tell (ps fails, or the start was never read), which counts as running everywhere and is
        never signalled."""
        pid, started = row.get("pid"), row.get("pid_start")
        if not pid:
            return False
        try:
            now = processes.started(pid)
        except processes.Unlisted:
            return None
        if now is None:
            return False
        return processes.same_start(now, started) if started else None

    def stop(self, sid: str, timeout: float = 10.0, tell: bool = True, cause: str = "stop",
             state: Optional[str] = None) -> bool:
        """Stop the session's program and confirm it's gone: SIGTERM to its process group, SIGKILL after `timeout`,
        then the pid and start time Relay recorded are checked too. False if anything survived. A continue message
        still waiting fails with it, and Charles is told that Relay stopped it, for a "move", a "restart" or a plain
        "stop" (`cause`), unless `tell` is False for a caller that tells him itself (settle_sent). It rests as `state`
        says, or else parked, or stopped mid-turn."""
        with exclusive(self.cfg):
            row = self.require(sid)
            if not self.tmux.stop(sid, timeout=timeout) or not self._kill_recorded(row, timeout):
                return False
            self.db.upsert("sessions", {"id": sid, "pid": None, "pid_start": None})
            self.settle_sent(sid, tell, stopped=cause)
            state = state or rest_state(row.get("state"))
            set_state(self.db, sid, state)
            log.info("stopped %s's program for a %s, so it rests as %s", sid, cause, state)
            return True

    @staticmethod
    def _kill_recorded(row: dict, timeout: float) -> bool:
        """Make sure the program Relay recorded is gone, if it outlived its window (a tmux server that went away):
        SIGTERM to its group, then SIGKILL. Only a program known to be the one recorded is signalled. True once it's
        gone; False if it survived, or Relay can't tell. While it waits, a pid the kernel says nobody has asks no ps
        whether it's still the one recorded."""
        pid = row.get("pid")
        for sig, wait in ((signal.SIGTERM, timeout), (signal.SIGKILL, 5.0)):
            if not pid or processes.gone(pid) or Sessions._recorded_runs(row) is not True:
                break
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                break
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and not processes.gone(pid) and Sessions._recorded_runs(row) is True:
                time.sleep(0.05)
        return Sessions._recorded_runs(row) is False

    def reap(self) -> list:
        """Chat windows whose program has ended without Charles ending it (a crash, or a restart of the mini, which
        tells it to end: Ingest leaves such a chat as it was): each comes back, or rests, as _bring_back says. The
        chats that rested. First, Relay's window for a chat another program took up gives way to it (yield_window)."""
        ended = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held:
                return ended
            for row in self.db.rows("sessions", "archived = 0 AND remote = 'server' AND pid IS NOT NULL"):
                self.yield_window(row)
            now = time.time()
            gone = lambda row: row.get("state") in LIVE_STATES and not self.running(row)
            with self.one_listing():
                for row in self._caught_up(self.db.rows("sessions", f"archived = 0 AND {LIVE_SQL}", order="rowid"),
                                           gone):
                    if not self._bring_back(row, now):
                        ended.append(row["id"])
        return ended

    def yield_window(self, row: dict) -> bool:
        """Stop Relay's own window for a chat another program took up, which Ingest marks a server's chat, so the
        conversation keeps one program. Its row follows the other program, so its state stays as it is. Charles is
        told once the window has closed, or, once, that it won't. False if the window's program wouldn't stop."""
        with exclusive(self.cfg):
            sid = row["id"]
            running = self.tmux.alive(sid) or self._recorded_runs(row) is True
            if not self.tmux.stop(sid) or not self._kill_recorded(row, 10.0):
                log.warning("Relay's window for %s wouldn't stop, though another program runs it", sid)
                if sid not in self._unyielded:
                    self._unyielded.add(sid)
                    self.db.notice(notices.window_kept(row))
                return False
            self.tmux.kill_window(sid)
            self.db.upsert("sessions", {"id": sid, "pid": None, "pid_start": None})
            log.info("stopped Relay's window for %s, which another program runs now", sid)
            self._unyielded.discard(sid)
            if running:
                self.db.notice(notices.window_closed(row))
            return True

    def _caught_up(self, rows: list, gone) -> list:
        """The rows `gone` picks, as they are once the spool has been read. A chat ended normally, by /exit from the
        phone say, ran SessionEnd before its program went, and a chat its server brought back reported starting:
        read now, those aren't taken for programs that ended unseen."""
        found = [row for row in rows if gone(row)]
        if not found or self.sync is None:
            return found
        self.sync()
        fresh = [self.db.get("sessions", row["id"]) for row in found]
        return [row for row in fresh if row is not None and gone(row)]

    def _rest(self, row: dict, state: Optional[str] = None, error: Optional[str] = None, tell: bool = True,
              why: Optional[str] = None) -> None:
        """A session whose program ended without Charles ending it: parked if it was idle, or stopped mid-turn, unless
        `state` says otherwise, and Charles is told, on every screen, when it's stopped, with how to bring it back, and
        of a continue message that won't go in (settle_sent), unless the caller tells him why itself. Relay Host's log
        says `why`, when the caller hasn't said it there itself."""
        state = state or rest_state(row.get("state"))
        if why:
            log.info("%s rests as %s: %s", row["id"], state, why)
        self.db.upsert("sessions", {"id": row["id"], "pid": None, "pid_start": None})
        self.settle_sent(row["id"], tell)
        set_state(self.db, row["id"], state, error=error)
        if state == "stopped" and tell:
            self._wait_for_charles(row["id"], notices.stopped_mid_turn(row))

    def mid_turn(self, row: dict) -> bool:
        """Whether the session is in the middle of a turn: running, waiting on you or failed partway by its hooks, or
        with a continue message Relay pasted that Claude Code has taken (its transcript has it) but not yet reported.
        One that never reached Claude Code started nothing, and fails (settle_sent)."""
        if row.get("state") in ("running", "needs_you", "error"):
            return True
        return any(transcript_has(row.get("transcript"), prompt["text"])
                   for prompt in self.db.rows("prompts", "session = ? AND status = 'sent'", (row["id"],)))

    def turn_open(self, row: dict) -> bool:
        """Whether the session is in a turn that a stop now would cut off: it's mid-turn, and it isn't a chat whose turn
        Charles stopped in Claude's apps, nor one Claude Code recorded as over though its Stop hook never reached
        Relay (a full disk, say). Claude Code runs no hook for a stopped turn, so the chat's hooks still say running;
        its transcript ends the turn with Claude Code's mark instead, or, for a finished one, with its records of the
        turn ending (turn_finished), and the chat is set idle here, as its turn is over. A turn stopped with a local
        Escape before Claude's first reply gets no mark, though one stopped from Claude's apps does, so whether a cut
        turn carries on is decided once its program is gone, by what its screen showed and what Claude had written
        (_bring_back, Transfer.finish)."""
        if not self.mid_turn(row):
            return False
        transcript = row.get("transcript")
        if not turn_stopped(transcript) and not turn_finished(transcript):
            return True
        if row.get("state") in MID_TURN:
            set_state(self.db, row["id"], "idle")
        return False

    def turns_under_way(self, servers_only: bool = False) -> list:
        """The sessions in a turn, or about to be, and those with background work still running (under_way)."""
        return list(self.under_way(servers_only))

    def under_way(self, servers_only: bool = False) -> dict:
        """What a stop of each session's program would cut now, by its ID, in the order Relay first knew them: "turn"
        for one in a turn, or about to be: running or waiting on you, or with a continue message, pasted and not yet
        reported by Claude Code, or waiting to carry a cut-off turn on. Not a chat whose turn Charles stopped in
        Claude's apps (turn_open sets it idle), nor one stopped before Claude's first reply, whatever its hooks say: a
        chat window whose screen shows Claude idle at its prompt, or a server's chat whose prompt has had nothing after
        it for longer than a first think takes (FIRST_THINK). "background" for one with no turn whose program runs
        background work (background). With `servers_only`, only the chats a server runs, which are all a release's
        restart stops (Ruling 35)."""
        busy = {}
        where = f"archived = 0 AND {LIVE_SQL}" + (" AND remote = 'server'" if servers_only else "")
        for row in self.db.rows("sessions", where, order="rowid"):
            if self.continues(row["id"]):
                busy[row["id"]] = "turn"
            elif (row.get("state") in MID_TURN and self.turn_open(row) and not self._idle_on_screen(row)
                  and not self._stopped_early(row)):
                busy[row["id"]] = "turn"
            elif self.background(row):
                busy[row["id"]] = "background"
        return busy

    def background(self, row: dict) -> list:
        """The background work the chat's program runs, a shell or an agent Claude started there
        (Host.transcripts.background_work): only since that program started, as what an earlier program ran ended
        with it, and wherever in the transcript it started. A chat window's started when Relay started it; a server's
        chat's at its last SessionStart. The transcript's reader reads on from where it last stopped, so a restart
        that waits on it, looking every few seconds, reads only what was written since."""
        return background_work(row.get("transcript"), background_since(row))

    def _idle_on_screen(self, row: dict) -> bool:
        """Whether a chat window shows Claude idle at its prompt. A local Escape before Claude's first reply leaves
        no hook and no stop mark (Claude Code 2.1.330 and 2.1.332 put the prompt back in the box), so only the screen
        says that turn is over; a stop from Claude's apps marks it. A chat a server runs has no window of Relay's."""
        return row.get("remote") != "server" and self.turn_on_screen(row["id"]) == "idle"

    @staticmethod
    def _stopped_early(row: dict) -> bool:
        """Whether a server's chat, which no screen of Relay's shows, has had nothing after its last prompt for
        longer than a first think takes: Charles stopped it before Claude's first reply."""
        asked = unanswered_since(row.get("transcript")) if row.get("remote") == "server" else None
        return asked is not None and time.time() - asked > FIRST_THINK

    def turn_on_screen(self, sid: str) -> Optional[str]:
        """What the session's window shows of its turn: "running" while its footer says "esc to interrupt", which
        Escape would stop (Host.screen), "idle" while its prompt box is up and its footer says no turn runs, and None
        when it shows neither, as with a question in the box's place, or can't be read. Relay reads it just before it
        stops a chat's program, as no record says so after."""
        try:
            screen = self.tmux.capture(sid, lines=0)
        except TmuxError:
            return None
        if turn_under_way(screen):
            return "running"
        return "idle" if prompt_up(screen) else None

    def tell_unanswered(self, row: dict, cause: str) -> None:
        """Tell Charles that a turn under way when its program stopped didn't carry on, as Claude hadn't begun to
        answer its prompt: it may have been stopped there with a local Escape, which leaves no mark (a stop from
        Claude's apps leaves one, and turn_open reads it), and in bypass mode sending it again could do what was
        stopped (Ruling 21). The cause is "move", "restart", or "end" for a program that ended on its own."""
        self.db.notice(notices.unanswered(row, cause))

    def tell_kept(self, row: dict, cause: str) -> None:
        """Tell Charles that a cut-off turn didn't carry on, though Claude had begun to answer, as it was waiting for
        him (kept_from_carrying): carrying it on would go past what he hadn't answered or approved. The cause is
        "move", "restart", or "end" for a program that ended on its own."""
        self.db.notice(notices.kept(row, cause))

    def _bring_back(self, row: dict, now: float) -> bool:
        """Start again, in a window of its own under the current plan, a Remote Control chat whose program ended
        without Charles ending it, while it's still open: with a prompt or a reply in the last three days, as a chat
        window quieter than that is closed (close_idle). Otherwise it rests, and Charles brings it back by hand
        (notices.by_hand). True once it has started.

        One cut off mid-turn gets the continue message, as after a move, once Claude had begun to answer: with no
        screen left to read, only an answer in the transcript shows the turn was running, and not stopped before
        Claude's first reply with a local Escape, which leaves no mark. One that hadn't comes back without it, and
        Charles is told (Ruling 21). One that had ended in an API error comes back without it too, unless a usage
        limit stopped it (carry_on, Ruling 28). So does one that was waiting for him, and he's told (kept_from_carrying), whatever
        mode it ran in otherwise (Ruling 36). Nor does one that already came back on its own with nothing typed in it
        since: a turn that keeps ending its program waits, stopped, to be brought back by hand. One that ends again
        within minutes of coming back waits too. Nothing comes back on its own while a transfer runs, which carries
        what it moves. A turn Charles stopped himself is over, and nothing carries it on. Whatever keeps it from coming
        back, Charles gets one notice for it, its cut-off turn included."""
        sid, plan_id = row["id"], self.plans.current()
        if row.get("remote") == "window" and ended_in_apps(row.get("transcript"), row.get("launched") or 0):
            self._rest(row, "parked", tell=False, why=ENDED_IN_APPS)  # Charles ended it there (park_ended_in_apps)
            return False
        in_turn = self.turn_open(row)
        row = self.db.get("sessions", sid) or row  # a turn found stopped has just been set idle
        transcript = row.get("transcript")
        carry = carry_on(row.get("state") == "error", api_error(transcript), False,
                         reply_began(transcript)) if in_turn else None
        kept = bool(carry) and kept_from_carrying(row.get("state"), waits_for_charles(transcript))
        cut_off = bool(carry) and not kept
        active, revived = row.get("last_activity") or 0, row.get("revived")
        if plan_id is None or self._transfer_unfinished() or now - active > IDLE_CLOSE_SECONDS:
            self._rest(row, why="no plan is current" if plan_id is None else
                       "a move or a restart is under way, which carries what it moves" if self._transfer_unfinished()
                       else "no prompt or reply in three days")
            return False
        if revived and now - revived < REVIVE_AGAIN_SECONDS:
            log.warning("%s ended again %.0f seconds after it came back, so it waits to be brought back by hand", sid,
                        now - revived)
            self._rest(row)
            return False
        if cut_off and revived and active <= revived:
            log.warning("%s was cut off mid-turn again, with nothing typed since it came back, so it waits to be "
                        "brought back by hand", sid)
            self._rest(row, "stopped")
            return False
        holder = self.holder(self.claude_id(row))
        if holder:  # one notice says why it waits, and of its cut-off turn
            continuing = self.continues(sid)
            if holder == UNLISTED:  # the mini's programs couldn't be listed: another may have it open
                self._rest(row, error="unlisted", tell=False,
                           why="Relay couldn't list the mini's programs to see whether another has it open")
                text = notices.unchecked(row, continuing)
            else:
                log.warning("%s is open in another program on the mini (pid %s), so it waits to be brought back by "
                            "hand", sid, holder)
                self._rest(row, error="held_elsewhere", tell=False)
                text = notices.held(row, continuing)
            self._wait_for_charles(sid, text)
            return False
        unsent = None  # the continue message its program never took, told of once Relay knows how this ends
        try:
            self.db.upsert("sessions", {"id": sid, "revived": now})  # first, so a start that fails isn't retried
            unsent = self.settle_sent(sid, tell=False)  # its program is gone: what it never got is settled
            self.resume_remote(sid, plan_id)
        except (HostError, TmuxError, OSError, subprocess.SubprocessError, sqlite3.Error) as error:
            log.warning("couldn't bring %s back: %s", sid, error)
            self._rest(row, "stopped", error="start_failed", tell=False)
            self._wait_for_charles(sid, notices.start_failed(row, unsent))
            return False
        if unsent:
            self._cut_short(self.db.get("sessions", sid) or row, unsent)
        log.info("brought %s back under plan %s", sid, plan_id)
        if in_turn:
            log_carry(sid, "end", carry, kept)
        if cut_off:
            self.queue_continue(sid, str(uuid.uuid4()))
        elif kept:
            self.tell_kept(row, "end")
        elif carry is False:
            self.tell_unanswered(row, "end")
        return True

    def park_ended_in_apps(self) -> list:
        """Each chat window whose chat Charles ended or archived in Claude's apps since its program started: 2.1.332
        only disconnects such a chat's Remote Control (code 4090), and its program runs on, where a move or a restart
        would bring the chat back to his phone. Its transcript says so (_ended_in_apps), once its Remote Control has
        come on: before that it's watch_remote's. Its program stops and the chat parks, and nothing
        is said, as Charles did it himself: a continue message waiting for it fails with it. It's never carried or
        brought back on its own (_bring_back), and a resume by hand brings it back. Nothing parks while a transfer
        runs, which parks first (Transfer.begin). The chats parked."""
        parked = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return parked
            rows = self.db.rows("sessions", f"archived = 0 AND remote = 'window' AND rc_pending IS NULL AND "
                                            f"{LIVE_SQL}", order="created")
            for row in rows:
                if not self.tmux.alive(row["id"]) or not self._ended_in_apps(row):
                    continue  # a program that ended is the reaper's
                if not self.stop(row["id"], tell=False, state="parked"):
                    log.warning("the program for %s wouldn't stop, though its chat was ended in Claude's apps",
                                row["id"])
                    continue
                self.tmux.kill_window(row["id"])
                self._unended.pop(row["id"], None)
                self._noticed.pop(row["id"], None)
                log.info("parked %s: %s", row["id"], ENDED_IN_APPS)
                parked.append(row["id"])
        return parked

    def _ended_in_apps(self, row: dict) -> bool:
        """Whether the chat window's chat was ended or archived in Claude's apps since its program started, as its
        transcript says (Host.transcripts.ended_in_apps): never its screen, which can show Claude, or a tool, quoting
        the line. A transcript read with no word of it isn't read again while it stays as it was, for the same
        program."""
        transcript, launched = row.get("transcript"), row.get("launched") or 0
        try:
            found = os.stat(transcript) if transcript else None
        except OSError:
            found = None
        seen = (found.st_size, found.st_mtime_ns, found.st_ino, launched) if found else None
        if seen is not None and self._unended.get(row["id"]) == seen:
            return False
        if ended_in_apps(transcript, launched):
            return True
        if seen is not None:
            self._unended[row["id"]] = seen
        return False

    def close_idle(self, now: Optional[float] = None) -> list:
        """Close each chat window that has had no prompt or reply in Claude's apps for three days. Ending or
        archiving a chat there only disconnects it, so its program would run on. The program stops and the row
        rests, parked unless it never got going, and a resume by hand brings the conversation back. A turn under way
        is left alone, unless it was stopped: by its mark, or, for a local Escape before Claude's first reply, which
        leaves none, by a screen showing Claude idle at its prompt. So is one whose program still runs background work
        (a shell or an agent Claude started there), which a close would stop at a moment Charles didn't choose, and a
        chat a server runs, which ends with its server. Nothing closes while a transfer runs."""
        now = time.time() if now is None else now
        closed = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return closed
            for row in self.db.rows("sessions", f"archived = 0 AND remote = 'window' AND {LIVE_SQL}", order="created"):
                state, quiet = row.get("state"), now - (row.get("last_activity") or 0)
                if quiet < IDLE_CLOSE_SECONDS:
                    continue
                if state in MID_TURN and self.turn_open(row):
                    if not self._idle_on_screen(row):
                        continue
                    set_state(self.db, row["id"], "idle")  # its turn is over, though no hook said so
                if self.background(row):
                    continue
                if not self.stop(row["id"]):
                    log.warning("close_idle: the program for %s wouldn't stop", row["id"])
                    continue
                self.tmux.kill_window(row["id"])
                log.info("closed %s's window: no prompt or reply in Claude's apps for three days", row["id"])
                closed.append(row["id"])
        return closed

    def revive(self, now: Optional[float] = None, servers: Optional[dict] = None) -> list:
        """The chats whose programs ended unseen. Without `servers`, after a restart: each chat window
        whose program no longer runs. With `servers`, {folder path: start of the server now running there, or None
        when none runs}, for the folders whose earlier servers' chats are due (Servers.ended): each live chat such a
        folder's server ran that Relay last saw start before that server did, or at all when none runs. A server's
        chats are known only by their hooks, and one that ended, with the mini or on its own, sent none for them; a
        server started again brings back its own recent chats, each reporting starting. A chat counts for the
        deepest served folder its own folder is in. Each comes back as _bring_back says, or rests. Either way, a
        server's chat whose folder isn't served any more rests, as its server has stopped. The chats that came
        back."""
        now = time.time() if now is None else now
        served = [Path(folder["path"]).resolve() for folder in Folders(self.db, self.cfg).rows()]
        due = {Path(path).resolve(): start for path, start in (servers or {}).items()}

        def gone(row: dict) -> bool:
            if row.get("state") not in LIVE_STATES:
                return False
            if row["remote"] != "server":
                return servers is None and not self.running(row)
            folder = folder_of(row.get("cwd"), served)
            if folder is None:
                return True
            return folder in due and (due[folder] is None or (row.get("last_start") or 0) < due[folder])

        revived = []
        with exclusive(self.cfg), self.one_listing():
            rows = self.db.rows("sessions", f"archived = 0 AND {LIVE_SQL}", order="created")
            for row in self._caught_up(rows, gone):
                if row["remote"] == "server" and folder_of(row.get("cwd"), served) is None:
                    self._rest_ended(row)
                elif self._bring_back(row, now):
                    revived.append(row["id"])
        return revived

    def running_on(self, servers: dict) -> dict:
        """Of the folders whose earlier servers' chats are due to be looked at (Servers.ended), as revive takes them,
        those where such a chat runs background work (background): {folder path: [(its row, "background")]}. A
        server's chat can run on out of the pane of the server that ended, and ending it (Servers.left_over) would
        stop that work for good, which Relay never does on its own: its folder waits while what that server left
        still runs (HostApp.revive_served). A turn under way is cut and carries on in the chat's window, as a
        restart's does."""
        served = [Path(folder["path"]).resolve() for folder in Folders(self.db, self.cfg).rows()]
        due = {Path(path).resolve(): path for path in servers}
        held = {}
        for row in self.db.rows("sessions", f"archived = 0 AND remote = 'server' AND {LIVE_SQL}", order="rowid"):
            folder = folder_of(row.get("cwd"), served)
            if folder not in due:
                continue
            start = servers[due[folder]]
            if (start is None or (row.get("last_start") or 0) < start) and self.background(row):
                held.setdefault(due[folder], []).append((row, "background"))
        return held

    def rest_ended(self, now: Optional[float] = None, wait: Optional[float] = None) -> list:
        """Each server's chat whose program ended, told to, while its own server still ran (Ingest notes when), once
        `wait` has passed, ENDED_WAIT unless the caller says, and that server still runs as it did: it ended the chat
        for Claude's apps, where Charles ended or archived it, so the chat rests, and nothing is said. One whose server
        has exited or started again since ended with that server, and stays as it was, for revive to bring it back
        with the server's others. Nothing is decided while a transfer runs: its journal says where each of its chats
        goes, and so a move or a restart decides first, with no wait (Transfer.begin), as it would otherwise carry
        such a chat back to Claude's apps. The caller makes sure no server is being stopped meanwhile
        (HostApp.rest_ended, Transfer._rest_ended). The chats that rested."""
        now = time.time() if now is None else now
        wait = ENDED_WAIT if wait is None else wait
        rested = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return rested
            folders = Folders(self.db, self.cfg)
            for row in self.db.rows("sessions", f"archived = 0 AND remote = 'server' AND ended IS NOT NULL AND "
                                                f"{LIVE_SQL}", order="created"):
                if now - row["ended"] < wait or not folders.own_server_runs(row, self.tmux):
                    continue
                self._rest(row, tell=False, why="it was ended in Claude's apps, as its server serves on")
                self.db.upsert("sessions", {"id": row["id"], "ended": None})
                rested.append(row["id"])
        return rested

    def rest_folder(self, path: str, served: list) -> list:
        """The chats a folder's server ran, once that server has stopped for good, as when the folder is removed:
        each rests, and a resume by hand brings it back. `served` is every served folder, this one among them, so a
        chat of a folder served inside it stays its own. The chats that rested."""
        folder, served = Path(path).resolve(), [Path(p).resolve() for p in served]
        rested = []
        for row in self.db.rows("sessions", "archived = 0 AND remote = 'server'"):
            if row.get("state") in LIVE_STATES and folder_of(row.get("cwd"), served) == folder:
                self._rest_ended(row)
                rested.append(row["id"])
        return rested

    def _rest_ended(self, row: dict) -> None:
        """A server's chat that ended with its server, for good, as its folder was removed from Relay: it rests, as
        idle if Charles had stopped its turn. One stopped mid-turn waits for him to bring it back by hand, and he's
        told it stopped because its folder was removed, not that Claude Code stopped."""
        self.turn_open(row)
        row = self.db.get("sessions", row["id"]) or row
        stopped = rest_state(row.get("state")) == "stopped"
        self._rest(row, tell=not stopped, why="its folder was removed from Relay")
        if stopped:
            self._wait_for_charles(row["id"], notices.folder_removed(row))

    # Prompts

    def queue_continue(self, session: str, prompt_id: str, text: str = CONTINUE) -> dict:
        """Queue a continue message for deliver to paste, the only kind of prompt Relay ever pastes (CONTINUES). The
        same ID again returns it as it is, so a journal finished twice queues it once (continue_id)."""
        with self.db.transaction():
            existing = self.db.get("prompts", prompt_id)
            if existing is not None:
                return {"id": prompt_id, "status": existing["status"]}
            self.require(session)
            self.db.upsert("prompts", {"id": prompt_id, "session": session, "text": text, "status": "queued",
                                       "created": time.time(), "sent": None, "delivered": None})
            self.db.add_event(session, "prompt.status", {"id": prompt_id, "status": "queued"})
        return {"id": prompt_id, "status": "queued"}

    def _transfer_unfinished(self) -> bool:
        return bool(self.db.rows("transfers", "finished IS NULL"))

    def deliver(self) -> list:
        """Paste the oldest queued continue message of each idle session: the only prompts Relay pastes, as one the
        removed chat window queued fails at startup (fail_leftovers). A session at rest waits to be brought back by
        hand first. Skipped while a transfer runs: its continue messages send once their sessions are back. One is
        never pasted after a prompt of Charles's own (_moved_on). With no prompt queued or sent, which is nearly always,
        there's nothing to paste or confirm, and it takes no lock."""
        sent = []
        pending = self.db.conn().execute("SELECT 1 FROM prompts WHERE status IN ('queued', 'sent') LIMIT 1")
        if pending.fetchone() is None:
            return sent
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return sent
            self._confirm_sent(time.time())
            waiting = self.db.conn().execute(
                "SELECT session FROM prompts WHERE status = 'queued' AND text IN (?, ?) GROUP BY session "
                "ORDER BY MIN(created)", CONTINUES).fetchall()
            for (sid,) in waiting:
                row = self.db.get("sessions", sid)
                if row is None or row.get("archived"):
                    continue
                self._moved_on(row)
                if row.get("state") not in ("idle", "error") or time.time() - (row.get("updated") or 0) < self.settle:
                    continue
                if self.db.rows("prompts", "session = ? AND status = 'sent'", (sid,)) or not self.tmux.alive(sid):
                    continue
                blocked = self._blocked(row)
                if blocked == "running":  # a turn that isn't a cut one runs there: nothing is pasted on top
                    self._moved_on(row, running=True)
                elif blocked == "prompt":  # a notice Claude Code closes itself stands in the box's place for a minute
                    self._close_notice(row)
                    self._hold(row, blocked)
                elif blocked and blocked != "remote":  # one whose Remote Control doesn't come on is watch_remote's
                    self._hold(row, blocked)
                if blocked:
                    continue
                queued = self.continues(sid, ("queued",), order="created")
                if not queued:
                    continue
                prompt = queued[0]
                if (prompt.get("created") or 0) < (row.get("launched") or 0):
                    log.warning("deliver: a continue message for %s was queued for an earlier program", sid)
                    self._mark(prompt, "failed")  # it belonged to a program that has ended (settle_sent)
                    self._cut_short(row, prompt)
                    continue
                try:
                    self.tmux.paste(sid, prompt["text"])
                    self.tmux.enter(sid)
                except TmuxError as error:
                    log.warning("deliver: paste into %s failed: %s", sid, error)
                    continue
                self.db.upsert("prompts", {"id": prompt["id"], "status": "sent", "sent": time.time()})
                self.db.add_event(sid, "prompt.status", {"id": prompt["id"], "status": "sent"})
                sent.append(prompt["id"])
        return sent

    def continue_after_limits(self, now: Optional[float] = None) -> list:
        """Carry on each chat window a usage limit stopped once the limit has reset, as Charles asked (5 December
        2026): the continue message, pasted LIMIT_GRACE after the reset Claude Code named, once for each stop, while
        the transcript still ends in it (_limit_stop), so a chat Claude Code's own continue, or Charles, carried on
        is left alone. A stop that names no reset, or one further out than LIMIT_HORIZON, is left for Charles.
        Nothing is typed into a window whose prompt box isn't up (_blocked: a question in its place, a turn running)
        or holds a draft: each pass looks again, and Charles isn't told, as the chat waits for whoever is at that
        screen. A chat its folder's server runs has no window of Relay's to type into, so only Claude Code's own
        continue carries it on. Skipped while a transfer runs, which carries its chats on itself. The prompt IDs
        sent."""
        now = time.time() if now is None else now
        rows = self.db.rows("sessions", "archived = 0 AND remote = 'window' AND state = 'error'")
        for gone in set(self._limits) - {row["id"] for row in rows}:
            del self._limits[gone]
        due = []
        for row in rows:
            stop = self._limit_stop(row)
            if stop is not None and stop["resets"] is not None and now >= stop["resets"] + LIMIT_GRACE \
                    and self.db.get("prompts", stop["prompt"]) is None:
                due.append(row["id"])
        sent = []
        if not due:
            return sent
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return sent
            for sid in due:
                prompt = self._continue_limited(sid)
                if prompt is not None:
                    sent.append(prompt)
        return sent

    def _limit_stop(self, row: dict) -> Optional[dict]:
        """Claude Code's record of the usage limit that ended the chat's last turn (Host.transcripts.limit_stop), with
        its continue message's ID (`prompt`) and when that may go: `resets`, the reset the record names, or None for
        one that names none, or one further out than LIMIT_HORIZON. None when no usage limit ended the turn. The
        transcript is read again only once it has changed, and each stop is logged once."""
        transcript = row.get("transcript")
        try:
            found = os.stat(transcript) if transcript else None
        except OSError:
            found = None
        seen = (found.st_size, found.st_mtime_ns, found.st_ino) if found else None
        kept = self._limits.get(row["id"])
        if kept is not None and seen is not None and kept[0] == seen:
            return kept[1]
        stop = limit_stop(transcript)
        if stop is not None:
            stop["prompt"] = limit_continue_id(row["id"], stop["id"])
            stop["resets"] = resets = limit_resets(stop["text"], stop["time"])
            if resets is not None and resets - stop["time"] > LIMIT_HORIZON:
                stop["resets"] = None
            if kept is None or kept[1] is None or kept[1]["prompt"] != stop["prompt"]:
                if stop["resets"] is not None:
                    log.info("%s was stopped by its usage limit, which resets at %s: Relay carries it on %d minutes "
                             "after", row["id"], time.strftime("%H:%M", time.localtime(resets)), LIMIT_GRACE // 60)
                elif resets is not None:
                    log.info("%s was stopped by its usage limit, which resets %s, too far out for Relay to carry it "
                             "on", row["id"], time.strftime("%b %d at %H:%M", time.localtime(resets)))
                else:
                    log.info("%s was stopped by a usage limit that names no reset Relay can read (%r), so Relay "
                             "doesn't carry it on", row["id"], stop["text"][:120])
            elif kept[1].get("waited"):
                stop["waited"] = True
        self._limits[row["id"]] = (seen, stop)
        return stop

    def _continue_limited(self, sid: str) -> Optional[str]:
        """Paste the continue message into a chat window whose usage limit has reset (continue_after_limits), if it
        still ends in that stop and waits at Claude's prompt with nothing typed: its prompt ID, or None."""
        row = self.db.get("sessions", sid)
        if row is None or row.get("archived") or row.get("state") != "error" or not self.tmux.alive(sid):
            return None
        stop = self._limit_stop(row)
        if stop is None or self.db.get("prompts", stop["prompt"]) is not None \
                or self.db.rows("prompts", "session = ? AND status = 'sent'", (sid,)):
            return None
        try:
            blocked = self._blocked(row) or (
                "a draft in its box" if typed_in_box(self.tmux.capture(sid, lines=0, colours=True)) else None)
        except TmuxError as error:
            log.warning("%s's window couldn't be read: %s", sid, error)
            return None
        if blocked:
            if not stop.get("waited"):
                stop["waited"] = True
                log.info("%s's usage limit has reset, but its window isn't at Claude's prompt (%s): Relay looks "
                         "again", sid, blocked)
            return None
        try:
            self.tmux.paste(sid, CONTINUE)
            self.tmux.enter(sid)
        except TmuxError as error:
            log.warning("%s's continue message couldn't be pasted: %s", sid, error)
            return None
        now = time.time()
        self.db.upsert("prompts", {"id": stop["prompt"], "session": sid, "text": CONTINUE, "status": "sent",
                                   "created": now, "sent": now, "delivered": None})
        self.db.add_event(sid, "prompt.status", {"id": stop["prompt"], "status": "sent"})
        log.info("%s's usage limit has reset, so Relay sent its continue message", sid)
        return stop["prompt"]

    def fail_leftovers(self) -> list:
        """Fail each prompt still queued or sent that isn't one of Relay's continue messages: one the removed chat
        window queued, which Charles typed on a screen that no longer exists. Pasted days later, at a resume or a move,
        it would be work at a time he didn't choose. Run at startup. The prompts that failed."""
        with self.db.transaction():
            left = self.db.rows("prompts", "status IN ('queued', 'sent') AND (text IS NULL OR text NOT IN (?, ?))",
                                CONTINUES)
            for prompt in left:
                self._mark(prompt, "failed")
        if left:
            log.warning("failed %d prompt(s) the chat window had queued, so none is pasted later", len(left))
        return [prompt["id"] for prompt in left]

    def _moved_on(self, row: dict, running: bool = False) -> None:
        """A continue message waiting for a chat fails once Charles has moved on, so a cut-off turn never carries on
        after him (Ruling 19): its transcript shows he has asked something of the program it waits for, before the
        hook that says so has come (Ingest fails it then), or, `running`, the window shows a turn under way just before
        the paste. No cut turn runs in a window started again, so that one is his, or Claude Code's own. Relay's own
        continue message isn't his."""
        waiting = self.continues(row["id"], ("queued",))
        if waiting and (running or asked_since(row.get("transcript"), row.get("launched") or 0, ignore=CONTINUES)):
            log.info("%s has %s, so its continue message failed", row["id"],
                     "a turn under way in its window" if running else "a prompt of Charles's own in its transcript")
            for prompt in waiting:
                self._mark(prompt, "failed")

    def _blocked(self, row: dict) -> Optional[str]:
        """What keeps a chat window from taking a prompt, or None when nothing does. "remote" until its Remote Control
        is on, so that Charles sees the turn in Claude's apps; "running" while its screen shows a turn under way,
        which Claude Code would queue a paste behind, though its hook hasn't said so yet; then whatever stands in
        place of Claude's prompt box, which a paste and Enter would answer: the question Claude Code is asking, by
        its title, or "prompt" for anything else."""
        if row.get("rc_pending") is not None and not self._remote_on(row):
            return "remote"
        screen = self.tmux.capture(row["id"], lines=0)
        if turn_under_way(screen):
            return "running"
        return None if prompt_up(screen) else asking(screen) or "prompt"

    def _hold(self, row: dict, why: str) -> None:
        """A chat window that isn't at Claude's prompt holds its continue message until DIALOG_HOLD after it started.
        Then the message fails and Charles is told: the turn carried on hours later, once someone answered, would be
        work he didn't ask for."""
        sid = row["id"]
        if time.time() - (row.get("launched") or 0) < self.dialog_hold:
            return
        held = self.continues(sid, ("queued",))
        if not held:
            return
        for prompt in held:
            self._mark(prompt, "failed")
        log.warning("%s isn't at Claude's prompt (%s), so its continue message failed", sid, why)
        background = any(prompt["text"] == CONTINUE_BACKGROUND for prompt in held)
        self.db.notice(notices.not_at_prompt(row, why, background))

    def _remote_on(self, row: dict) -> bool:
        """Whether the chat window's Remote Control has come on since Relay started it, which it then notes (clearing
        rc_pending). Its line on the screen says so at once, until output scrolls it away: Claude Code draws in an
        alternate screen that keeps no history. Its transcript says so for good (remote_said)."""
        sid = row["id"]
        if REMOTE_ACTIVE not in self.tmux.capture(sid, lines=0) and not any(
                said.startswith(REMOTE_ACTIVE) for said in remote_said(row.get("transcript"), row["rc_pending"])):
            return False
        self.db.upsert("sessions", {"id": sid, "rc_pending": None})
        return True

    def watch_remote(self, now: Optional[float] = None, reached: Optional[float] = 0.0) -> list:
        """Each chat window Relay started that hasn't yet shown Remote Control active. Once it does, it's watched no
        more. Until then, Claude Code's "Enable Remote Control?", which an account that never had Remote Control asks
        in a chat's box's place, is answered (_enable). One that doesn't come on within rc_wait runs where no app can
        reach it, or beside another program that has Remote Control for its conversation: it's stopped, with what
        Claude Code said, for a resume by hand to try again. The wait counts from its start, or from when the mini
        reached Claude's service, if that's later (`reached`, Servers.reached): a chat brought back before the network
        is up, after a power cut say, waits for it, and while nothing has reached the service (None), none is stopped.
        The chats stopped."""
        now = time.time() if now is None else now
        stopped = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held:
                return stopped
            for row in self.db.rows("sessions", "archived = 0 AND remote = 'window' AND rc_pending IS NOT NULL"):
                sid = row["id"]
                if row.get("state") not in LIVE_STATES or not self.tmux.alive(sid):
                    continue  # a program that ended is the reaper's
                if self._remote_on(row):
                    continue
                self._enable(row)
                self._close_notice(row)
                if reached is None or now - max(row["rc_pending"], reached) < self.rc_wait:
                    continue
                # What Claude Code last said of this run's Remote Control: in its transcript, else on its screen, or
                # the question it asks there in place of Claude's prompt box.
                screen = self.tmux.capture(sid, lines=0)
                said = (remote_said(row.get("transcript"), row["rc_pending"])[-1:] or [next(
                    (line.strip() for line in reversed(screen.splitlines())
                     if "Remote Control" in line or "/remote-control" in line), "")])[0] or asking(screen) or ""
                log.warning("Remote Control didn't start for %s within %.0f seconds: %s", sid, self.rc_wait,
                            said or "nothing said")
                continuing = self.continues(sid)
                if not self.stop(sid, tell=False):  # its continue message, if it had one, fails with it: told here
                    log.warning("watch_remote: the program for %s wouldn't stop", sid)
                    continue
                self.tmux.kill_window(sid)
                self.db.upsert("sessions", {"id": sid, "rc_pending": None})
                set_state(self.db, sid, "stopped", error="remote_control")
                self._wait_for_charles(sid, notices.remote_failed(row, continuing, said))
                stopped.append(sid)
        return stopped

    def _enable(self, row: dict) -> None:
        """Answer "Enable Remote Control? (y/n)" with y, once for each start of the chat's window, as Relay's servers
        answer it for the plan (Host.servers) and its release check does for a moved chat: turning Remote Control on
        is Relay's own standing choice for the chats it runs, never an answer to anything of Charles's work. Only while
        the question waits on the bottom line with no prompt box up, so y is never typed into a prompt."""
        sid, launched = row["id"], row.get("launched")
        if self._enabled.get(sid) == launched:
            return
        screen = self.tmux.capture(sid, lines=0)
        if asking(screen) != ENABLE_ASK or prompt_up(screen, footer=None):
            return
        self._enabled[sid] = launched
        log.info("%s asked to enable Remote Control for its account, so Relay answered y", sid)
        self.tmux.answer_yes(sid)

    def clear_copies(self) -> list:
        """Close each window a copy to another account left running (Host.accounts), as a host that died mid-copy
        does, whose program would keep its chat's conversation open: at the host's start, and not while another of
        Relay's processes, a resume by hand say, may be making one. The windows that wouldn't close."""
        with exclusive(self.cfg, blocking=False) as held:
            if not held:
                return []
            stuck = accounts.clear(self.tmux)
        if stuck:
            log.warning("the copies left running in %s wouldn't stop", ", ".join(stuck))
        return stuck

    def close_notices(self) -> list:
        """Each chat window Relay runs that started within NOTICE_WINDOW, whatever its Remote Control or its queue,
        whose screen shows a notice Claude Code closes itself (2.1.334's start) gets Escape (_close_notice): a chat
        Charles uses from Claude's apps sits behind one for about a minute otherwise. Looks at most every NOTICE_PASS
        seconds, and lists the windows once. The windows closed."""
        now = time.monotonic()
        if now - self._notice_pass < NOTICE_PASS:
            return []
        self._notice_pass = now
        rows = self.db.rows("sessions", f"archived = 0 AND remote = 'window' AND {LIVE_SQL}")
        for sid in set(self._noticed) - {row["id"] for row in rows}:
            del self._noticed[sid]  # a window reaped or parked
        recent = [row for row in rows if time.time() - (row.get("launched") or 0) < NOTICE_WINDOW]
        if not recent:
            return []
        windows = self.tmux.windows()
        return [row["id"] for row in recent if row["id"] in windows and self._close_notice(row)]

    def _close_notice(self, row: dict) -> bool:
        """Press Escape on what stands in the prompt box's place and Escape answers (escape_closes): a notice Claude
        Code closes itself, which 2.1.334 starts with for about a minute, or "Claude in Chrome extension detected",
        which a new account is asked as a claude starts and Escape answers by keeping browser tools off, as they were.
        Again every NOTICE_EVERY seconds while it shows, as a dialog not yet taking keys loses a press. Escape changes
        no other setting, where Enter would pick an option. Only while the screen shows one, read again just before the
        key: never with a box up, and never while a turn runs. Logged at the first press for a start of the window, and
        once more if it took another. Whether it was pressed."""
        sid, launched = row["id"], row.get("launched")
        now = time.monotonic()
        began, last, count = self._noticed.get(sid, (launched, None, 0))
        if began != launched:
            began, last, count = launched, None, 0
        if last is not None and now - last < NOTICE_EVERY:
            return False

        def shown() -> Optional[str]:
            screen = self.tmux.capture(sid, lines=0)
            if turn_under_way(screen) or not escape_closes(screen):
                return None
            return "notice" if closing_notice(screen) else "chrome"
        found = shown()
        if not found or shown() != found:  # once more, right before the key
            return False
        self._noticed[sid] = (launched, now, count + 1)
        if count == 0:
            log.info("%s shows %s, and Escape closed it", sid, "a notice Claude Code closes itself"
                     if found == "notice" else "the Claude in Chrome question")
        elif count == 1:
            log.info("%s still showed it, and Escape closed it again", sid)
        self.tmux.send_keys(sid, "Escape")
        return True

    def _mark(self, prompt: dict, status: str) -> None:
        fields = {"id": prompt["id"], "status": status}
        if status == "delivered":
            fields["delivered"] = time.time()
        self.db.upsert("prompts", fields)
        self.db.add_event(prompt["session"], "prompt.status", {"id": prompt["id"], "status": status})

    def _confirm_sent(self, now: float) -> None:
        """A pasted prompt Claude Code hasn't reported: delivered if the transcript has it, else failed, and a
        continue message is told of on every screen, as a cut-off turn that didn't carry on. It is never pasted again
        on its own."""
        for prompt in self.db.rows("prompts", "status = 'sent' AND sent < ?", (now - self.confirm_seconds,)):
            session = self.db.get("sessions", prompt["session"]) or {"id": prompt["session"]}
            if transcript_has(session.get("transcript"), prompt["text"]):
                self._mark(prompt, "delivered")
                continue
            self._mark(prompt, "failed")
            if prompt["text"] in CONTINUES:
                self._cut_short(session, prompt, lost=True)

    def settle_sent(self, sid: str, tell: bool = True, stopped: Optional[str] = None) -> Optional[dict]:
        """The program a continue message was queued for has ended, been stopped (why Relay stopped it: `stopped`),
        or rested before the message was pasted: it fails, so nothing pastes it into a later program, long after the
        turn it was for, and Charles is told (_cut_short) unless the caller tells him itself. One pasted that the
        transcript has was delivered. The one that failed, if one did."""
        session = self.db.get("sessions", sid) or {"id": sid}  # a notice names it by its id at least
        failed = None
        for prompt in self.continues(sid):
            if prompt["status"] == "sent" and transcript_has(session.get("transcript"), prompt["text"]):
                self._mark(prompt, "delivered")
                continue
            self._mark(prompt, "failed")
            failed = prompt
        if failed is not None and tell:
            self._cut_short(session, failed, stopped)
        return failed

    def _cut_short(self, row: dict, prompt: dict, stopped: Optional[str] = None, lost: bool = False) -> None:
        """Tell Charles that a cut-off turn didn't carry on, or that Claude wasn't asked to restart the background work
        a stop cut: the program its continue message waited for ended first, on its own, or as Relay stopped it, which
        `stopped` says why ("move", "restart" or "stop"), or the message was `lost` on its way to Claude Code. No second
        one is sent, as he may have moved on in that chat (Ruling 18); he can ask Claude himself."""
        self.db.notice(notices.cut_short(row, self._cut_by(prompt), stopped, lost,
                                         background=prompt["text"] == CONTINUE_BACKGROUND))

    def _cut_by(self, prompt: dict) -> str:
        """What cut off the turn a continue message was for: "move" or "restart" for one a transfer queued (its ID is
        continue_id's), else "end", for one queued when its program ended on its own (_bring_back)."""
        for journal in self.db.rows("transfers", "started <= ?", (prompt.get("created") or 0,), order="started DESC"):
            if continue_id(journal["id"], prompt["session"]) == prompt["id"]:
                return "restart" if (journal.get("data") or {}).get("relaunch") else "move"
        return "end"
