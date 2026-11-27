"""Sessions: the chats Relay runs on the mini, and the continue messages it pastes into them.

Every session is a Remote Control chat. One a server started runs inside that server. Relay brings one back, after a
move, a restart or by hand, with `claude --resume <id> --remote-control` in bypass, with the Remote Control settings,
under the current plan, in a window of its own in Relay's tmux server, named after its ID. That window closes after
three days without a prompt or a reply. When a chat's program ends without Charles ending it, in a crash or a
restart of the mini, the chat comes back if it was live in the last day, and a turn it was cut off in carries on,
once Claude had begun to answer it. Before any program starts for a chat, Relay confirms the last one is gone by its
pid and start time, and that no other program has the conversation open, so one conversation never has two writers.
A chat window whose Remote Control doesn't come on is stopped with the reason, and nothing is typed into one before
it does, or while Claude Code is asking something there. Relay's continue message is pasted only into an idle chat,
once, and counts as delivered when Claude Code's own UserPromptSubmit hook reports it; when that report doesn't come,
the transcript is checked, and Charles is told rather than the message sent again.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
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
from Host import HostError, processes
from Host.config import HostConfig
from Host.db import HostDB, LIVE_STATES, MID_TURN, rest_state, set_state
from Host.folders import Folders, folder_of
from Host.ingest import CONTINUE
from Host.overlay import write_rc_settings
from Host.plans import Plans, claude_command
from Host.screen import ENABLE_ASK, asking, prompt_up, turn_under_way
from Host.tmux import HostTmux
from Host.transcripts import (REMOTE_ACTIVE, api_error, asked_since, entered_plan_mode, remote_said, reply_began,
                              transcript_has, turn_finished, turn_stopped, unanswered_since, waits_for_charles)

log = logging.getLogger("relay.host")

REMOTE_PERMISSION = "bypassPermissions"  # every Remote Control chat, as Charles chose
SETTLE_SECONDS = 1.0     # a session that just went idle gets this long before a paste (contract C1)
CONFIRM_SECONDS = 20.0   # how long a pasted prompt waits for UserPromptSubmit before the transcript is checked
IDLE_CLOSE_SECONDS = 3 * 86400  # a chat window with no prompt or reply for this long is closed
REVIVE_SECONDS = 24 * 3600      # a Remote Control chat active this recently comes back when its program ends
REVIVE_AGAIN_SECONDS = 5 * 60   # one that ends again this soon after coming back waits, so it can't loop
REVIVE_GRACE = 90.0             # how long a server started again has to bring back its own chats before Relay does
REVIVE_UNSERVED = 300.0         # how long a folder's chats wait for a server that serves before they come back
WAITING_SECONDS = 24 * 3600     # how long a screen that connects later is shown a warning it missed
HELD = "This conversation is open in another program on the mini. Close it there first."
UNLISTED = -1  # holder() when the mini's programs can't be listed: not a pid, but held all the same
UNCHECKED = ("Relay couldn't check whether another program on the mini has this conversation open. Try again in a "
             "moment.")
# Why a resume by hand waits: started now, the chat would run where the journal doesn't know it, on the plan before.
MOVING = "A move, or a restart of Claude Code, is under way. Try again once it's done."
# Why a chat isn't started: `--resume` has nothing to bring back, and `--session-id` would start an empty conversation.
NO_TRANSCRIPT = "Relay can't find this conversation's transcript, so it couldn't bring it back."
RC_WAIT = 60.0  # how long a chat window has to show Remote Control active before it's stopped as unreachable
DIALOG_HOLD = 120.0  # how long after a chat window starts a continue message waits for Claude's prompt
# How long a server's chat whose last prompt has nothing after it counts as Claude still at its first think. Claude
# Code records a block only once it's whole, so a long think writes nothing for minutes; a quarter of an hour without
# a block is far past one, and the turn is one Charles stopped before Claude's first reply, which leaves no mark.
FIRST_THINK = 15 * 60.0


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
            fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                os.close(fd)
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


def continue_id(transfer_id: str, session_id: str) -> str:
    """The continue message's prompt ID for a session a transfer carried, the same however often its journal is
    finished, so it's queued once."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"relay-continue:{transfer_id}:{session_id}"))


def carry_on(errored: bool, error: Optional[str], under_way: bool, replied: bool,
             idle: bool = False) -> Optional[bool]:
    """Whether a turn under way when its program stopped or ended carries on, once Charles hadn't stopped it himself:
    True to send the continue message; False when nothing shows it was running, its window's screen (`under_way`) or
    Claude's answer begun (`replied`), as one he stopped before Claude's first block leaves no mark, so he's told
    instead (Ruling 21); None when it had already ended in an API error (`errored`, the hooks' StopFailure, or the
    transcript's `error`), which Claude's apps showed him, so nothing was cut and nothing more is said, unless that
    was a usage limit: a move to a plan with room is how he gets round one, so that turn carries on (Ruling 28). A
    window whose screen showed Claude idle at its prompt just before Relay stopped it (`idle`) had no turn running:
    one Claude had answered was over, its Stop hook lost, so nothing more is said, and one it hadn't was stopped
    before Claude's first block, so he's told."""
    if errored or error is not None:
        return True if error == "rate_limit" else None
    if idle:
        return None if replied else False
    return bool(under_way or replied)


def kept_from_carrying(state: Optional[str], mode: Optional[str], asking: bool = False,
                       planning: bool = False) -> Optional[str]:
    """Why a cut-off turn mustn't carry on in bypass mode, which Relay brings every chat back in (Ruling 34): "waiting"
    when it was waiting for Charles, for an approval an earlier Relay's hooks held (needs_you) or, by its transcript,
    for his answer to a question or a plan to approve (`asking`), which carrying it on would go past; "outside" when
    it ran in another mode, as its hooks last said (`mode`), or went into plan mode after its prompt (`planning`),
    which no hook says: under approvals bypass would skip. None for a turn that ran in bypass, which carries on as it
    ran. A mode no hook has reported is bypass, the mode Relay starts every chat in."""
    if state == "needs_you" or asking:
        return "waiting"
    if planning or (mode or REMOTE_PERMISSION) != REMOTE_PERMISSION:
        return "outside"
    return None


def chat_name(row: dict) -> str:
    """How a notice names a session: its folder and title ("gleam: Fix the login screen"), or whichever it has, else
    its id. Every caller passes at least {"id": …}, a session's row that's gone among them."""
    folder, title = os.path.basename(row.get("cwd") or ""), row.get("title")
    return f"{folder}: {title}" if folder and title else title or folder or row["id"]


def by_hand(command: str, sid: str) -> str:
    """A command to run on the mini for a chat, with the short ID the command line takes: "python3 -m Host resume
    7f3c9a1e" brings it back, as no screen of Relay's has a Resume (Ruling 27), and "attach" shows its window. A
    notice ends with it, whole, to copy."""
    return f"python3 -m Host {command} {sid[:8]}"


def chat_args(conversation: str, settings: Path, effort: Optional[str] = None, new: bool = False,
              name: Optional[str] = None, model: Optional[str] = None) -> list:
    """claude's arguments for a Remote Control chat as Relay starts one (_launch): the conversation resumed, with Remote
    Control on, in bypass with the settings, at the effort it last ran with, which Claude Code doesn't keep. A resumed
    conversation keeps the model Claude Code saved with it. Relay's release check starts its own chats with these too
    (Host.release_check), so what it tests is what Relay runs: one `new`, begun with that ID and `name`, and each on a
    `model` of the check's."""
    args = ["--session-id" if new else "--resume", conversation, "--remote-control"]
    if name:
        args += ["--name", name]
    args += ["--permission-mode", REMOTE_PERMISSION, "--settings", str(settings)]
    if model:
        args += ["--model", model]
    if effort:
        args += ["--effort", effort]
    return args


def _sentence(text: str) -> str:
    """The text, ending as a sentence does."""
    return text if text.endswith((".", "!", "?", "…")) else text + "."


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
        self.dialog_hold = DIALOG_HOLD
        # Chats whose window wouldn't give way to the program that took them up, which Charles has been told of.
        self._unyielded: set = set()
        # The start of each chat window whose "Enable Remote Control?" Relay answered (_enable): once for each start.
        self._enabled: dict = {}

    # Rows

    def require(self, sid: str) -> dict:
        row = self.db.get("sessions", sid) if isinstance(sid, str) else None
        if row is None:
            raise HostError(f"There's no session {sid}.", 404)
        return row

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
            listed = processes.listing()
        except processes.Unlisted as error:
            log.warning("couldn't list the mini's programs to see who has %s open: %s", claude_id, error)
            return UNLISTED
        for found in listed:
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
            time.sleep(0.25)

    # Chats that wait for Charles

    def _wait_for_charles(self, sid: str, text: str) -> None:
        """The chat waits for Charles to bring it back by hand: he's told on every screen, and the notice stays noted
        on the chat, so a screen that connects later is told too (notices), until it runs again or he dismisses it."""
        with self.db.transaction():  # a screen's snapshot sees both or neither
            seq = self.db.add_event(None, "notice", {"level": "warn", "text": text, "chat": sid})
            self.db.upsert("sessions", {"id": sid, "waiting": seq})

    def notices(self, now: Optional[float] = None) -> list:
        """The warnings of the last day that a screen connecting now is still to be shown, oldest first: GET
        /v1/state's `notices`, for a screen that wasn't connected when they came, as a Mac asleep at night misses a
        revival's. Each stays until Charles dismisses it, and one that says how to bring a chat back
        (_wait_for_charles) only while that chat still waits for him. Older ones are left to python3 -m Host ls."""
        since = (time.time() if now is None else now) - WAITING_SECONDS
        waits = {row["waiting"] for row in self.db.rows("sessions", "archived = 0 AND waiting IS NOT NULL")}
        return [event for event in self.db.warnings_since(since)
                if not (event["data"] or {}).get("chat") or event["seq"] in waits]

    def dismiss(self, seq: int) -> None:
        """Charles dismissed a warning: no screen is shown it again, and a chat it was for no longer waits for him."""
        with self.db.transaction():
            if not self.db.dismiss_warning(seq):
                raise HostError("There's no such notice to dismiss.", 404)
            for row in self.db.rows("sessions", "waiting = ?", (int(seq),)):
                self.db.upsert("sessions", {"id": row["id"], "waiting": None})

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
        programs that fails, as Relay can't tell then."""
        with exclusive(self.cfg):
            holder = self.holder(self.claude_id(self.require(sid)))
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
        args = chat_args(self.claude_id(row), self.cfg.rc_settings, effort=row.get("effort"))
        if not self.cfg.rc_settings.exists():
            write_rc_settings(self.cfg)
        argv = claude_command(self.cfg, plan_dir, args, extra_env={"RELAY_SESSION": sid})
        # Starting, with this moment as `updated`, before the program runs: hooks from the program it replaces are
        # older than this, so ingest can tell them from the new program's.
        set_state(self.db, sid, "starting")
        launched = time.time()  # what Relay queues for this program from now on is this program's (settle_sent)
        self.db.upsert("sessions", {"id": sid, "plan": plan_id, "updated": launched, "launched": launched,
                                    "remote": "window", "rc_pending": launched})
        try:
            pid = self.tmux.open(sid, argv, Path(row["cwd"]))
        except (TmuxError, OSError) as error:
            set_state(self.db, sid, "stopped", error="start_failed")
            raise HostError(f"Couldn't start Claude Code for this session: {error}", 500) from error
        try:
            started = processes.started(pid) if pid else None
        except processes.Unlisted:
            started = None  # unknown: the program counts as running while its pid runs (_recorded_runs)
        self.db.upsert("sessions", {"id": sid, "pid": pid, "pid_start": started})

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

    def stop(self, sid: str, timeout: float = 10.0, tell: bool = True, cause: str = "stop") -> bool:
        """Stop the session's program and confirm it's gone: SIGTERM to its process group, SIGKILL after `timeout`,
        then the pid and start time Relay recorded are checked too. False if anything survived. A continue message
        still waiting fails with it, and Charles is told that Relay stopped it, for a "move", a "restart" or a plain
        "stop" (`cause`), unless `tell` is False for a caller that tells him itself (settle_sent)."""
        with exclusive(self.cfg):
            row = self.require(sid)
            if not self.tmux.stop(sid, timeout=timeout) or not self._kill_recorded(row, timeout):
                return False
            self.db.upsert("sessions", {"id": sid, "pid": None, "pid_start": None})
            self.settle_sent(sid, tell, stopped=cause)
            set_state(self.db, sid, rest_state(row.get("state")))
            return True

    @staticmethod
    def _kill_recorded(row: dict, timeout: float) -> bool:
        """Make sure the program Relay recorded is gone, if it outlived its window (a tmux server that went away):
        SIGTERM to its group, then SIGKILL. Only a program known to be the one recorded is signalled. True once it's
        gone; False if it survived, or Relay can't tell."""
        for sig, wait in ((signal.SIGTERM, timeout), (signal.SIGKILL, 5.0)):
            if Sessions._recorded_runs(row) is not True:
                break
            try:
                os.killpg(row["pid"], sig)
            except ProcessLookupError:
                break
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and Sessions._recorded_runs(row) is True:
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
            for row in self._caught_up(self.db.rows("sessions", "archived = 0"), gone):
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
                    self.db.add_event(None, "notice", {"level": "warn", "text": (
                        f"{chat_name(row)} was opened in another program on the mini, but Relay's own window for it "
                        f"won't close, so both have it open. Relay keeps trying. See it with: "
                        f"{by_hand('attach', sid)}")})
                return False
            self.tmux.kill_window(sid)
            self.db.upsert("sessions", {"id": sid, "pid": None, "pid_start": None})
            log.info("stopped Relay's window for %s, which another program runs now", sid)
            self._unyielded.discard(sid)
            if running:
                self.db.add_event(None, "notice", {"level": "warn", "text": (
                    f"{chat_name(row)} was opened in another program on the mini, so Relay closed its own window for "
                    "it.")})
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

    def _rest(self, row: dict, state: Optional[str] = None, error: Optional[str] = None, tell: bool = True) -> None:
        """A session whose program ended without Charles ending it: parked if it was idle, or stopped mid-turn, unless
        `state` says otherwise, and Charles is told, on every screen, when it's stopped, with how to bring it back, and
        of a continue message that won't go in (settle_sent), unless the caller tells him why itself."""
        state = state or rest_state(row.get("state"))
        self.db.upsert("sessions", {"id": row["id"], "pid": None, "pid_start": None})
        self.settle_sent(row["id"], tell)
        set_state(self.db, row["id"], state, error=error)
        if state == "stopped" and tell:
            self._wait_for_charles(row["id"], f"Claude Code stopped mid-turn in {chat_name(row)}. Bring it back on the "
                                              f"mini with: {by_hand('resume', row['id'])}")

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
        turn ending (turn_finished), and the chat is set idle here, as its turn is over. A turn stopped before
        Claude's first reply gets no mark, so whether a cut turn carries on is decided once its program is gone, by
        what its screen showed and what Claude had written (_bring_back, Transfer.finish)."""
        if not self.mid_turn(row):
            return False
        transcript = row.get("transcript")
        if not turn_stopped(transcript) and not turn_finished(transcript):
            return True
        if row.get("state") in MID_TURN:
            set_state(self.db, row["id"], "idle")
        return False

    def turns_under_way(self) -> list:
        """The sessions in a turn, or about to be: running or waiting on you, or with a continue message, pasted and
        not yet reported by Claude Code, or waiting to carry a cut-off turn on. Not a chat whose turn Charles stopped
        in Claude's apps (turn_open sets it idle), nor one stopped before Claude's first reply, whatever its hooks
        say: a chat window whose screen shows Claude idle at its prompt, or a server's chat whose prompt has had
        nothing after it for longer than a first think takes (FIRST_THINK)."""
        busy = []
        for row in self.db.rows("sessions", "archived = 0"):
            if row.get("state") not in LIVE_STATES:
                continue
            if self.db.rows("prompts", "session = ? AND status IN ('queued', 'sent') AND text = ?",
                            (row["id"], CONTINUE)):
                busy.append(row["id"])
            elif (row.get("state") in MID_TURN and self.turn_open(row) and not self._idle_on_screen(row)
                  and not self._stopped_early(row)):
                busy.append(row["id"])
        return busy

    def _idle_on_screen(self, row: dict) -> bool:
        """Whether a chat window shows Claude idle at its prompt. Charles stopping a turn before Claude's first reply
        leaves no hook and no stop mark (Claude Code 2.1.330 and 2.1.332 put the prompt back in the box), so only the
        screen says that turn is over. A chat a server runs has no window of Relay's."""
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
        answer its prompt: he may have stopped it there, which leaves no mark, and in bypass mode sending it again
        could do what he stopped (Ruling 21). The cause is "move", "restart", or "end" for a program that ended on
        its own."""
        name = chat_name(row)
        text = {"move": f"Relay moved {name} before Claude answered its last prompt, so it didn't send it on.",
                "restart": f"Relay restarted {name} before Claude answered its last prompt, so it didn't send it on.",
                "end": (f"{name} ended before Claude answered its last prompt, so Relay didn't send it on when it came "
                        "back.")}[cause]
        self.db.add_event(None, "notice", {"level": "warn", "text": text + " Send it again if you still want it."})

    def tell_kept(self, row: dict, cause: str, why: str) -> None:
        """Tell Charles that a cut-off turn didn't carry on, though Claude had begun to answer, as it was waiting for
        him or ran outside bypass (kept_from_carrying, `why`): Relay brought the chat back in bypass, where carrying
        it on would do what he hadn't approved or answered. The cause is "move", "restart", or "end" for a program
        that ended on its own."""
        name = chat_name(row)
        if why == "waiting":
            text = ({"move": f"Relay moved {name}", "restart": f"Relay restarted {name}", "end": f"{name} ended"}[cause]
                    + " while Claude was waiting for you, so "
                    + ("Relay didn't carry it on when it came back." if cause == "end" else "it didn't carry on.")
                    + " Reply to Claude there if you still want it to go on.")
        else:
            text = ({"move": f"Relay moved {name} and brought it back", "restart": f"Relay restarted {name} and "
                     "brought it back", "end": f"{name} ended, and Relay brought it back"}[cause]
                    + " in bypass mode, so it didn't carry on the turn it was in. Ask Claude to continue if you still "
                    "want it.")
        self.db.add_event(None, "notice", {"level": "warn", "text": text})

    def _bring_back(self, row: dict, now: float) -> bool:
        """Start again, in a window of its own under the current plan, a Remote Control chat whose program ended
        without Charles ending it, if it had a prompt or a reply in the last day. Otherwise it rests, and Charles
        brings it back by hand (by_hand). True once it has started.

        One cut off mid-turn gets the continue message, as after a move, once Claude had begun to answer: with no
        screen left to read, only an answer in the transcript shows the turn was running, and not stopped by Charles
        before Claude's first reply, which leaves no mark. One that hadn't comes back without it, and Charles is
        told (Ruling 21). One that had ended in an API error comes back without it too, unless a usage limit stopped
        it (carry_on, Ruling 28). So does one that was waiting for him or ran outside bypass, and he's told
        (kept_from_carrying, Ruling 34). Nor does one that already came back on its own with nothing typed in it
        since: a turn that keeps ending its program waits, stopped, to be brought back by hand. One that ends again
        within minutes of coming back waits too. Nothing comes back on its own while a transfer runs, which carries
        what it moves. A turn Charles stopped himself is over, and nothing carries it on. Whatever keeps it from coming
        back, Charles gets one notice for it, its cut-off turn included."""
        sid, plan_id = row["id"], self.plans.current()
        in_turn = self.turn_open(row)
        row = self.db.get("sessions", sid) or row  # a turn found stopped has just been set idle
        transcript = row.get("transcript")
        carry = carry_on(row.get("state") == "error", api_error(transcript), False,
                         reply_began(transcript)) if in_turn else None
        kept = kept_from_carrying(row.get("state"), row.get("permission_mode"), waits_for_charles(transcript),
                                  entered_plan_mode(transcript)) if carry else None
        cut_off = bool(carry) and kept is None
        active, revived = row.get("last_activity") or 0, row.get("revived")
        if plan_id is None or self._transfer_unfinished() or now - active > REVIVE_SECONDS:
            self._rest(row)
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
            continuing = self.db.rows("prompts", "session = ? AND status IN ('queued', 'sent') AND text = ?",
                                      (sid, CONTINUE))
            turn = ", and its cut-off turn won't carry on" if continuing else ""
            if holder == UNLISTED:  # the mini's programs couldn't be listed: another may have it open
                self._rest(row, error="unlisted", tell=False)
                text = (f"Relay couldn't check whether another program on the mini has {chat_name(row)} open, so it "
                        f"didn't start it again{turn}. Try again on the mini with: {by_hand('resume', sid)}")
            else:
                log.warning("%s is open in another program on the mini (pid %s), so it waits to be brought back by "
                            "hand", sid, holder)
                self._rest(row, error="held_elsewhere", tell=False)
                text = (f"{chat_name(row)} is open in another program on the mini, so Relay didn't start it "
                        f"again{turn}. Once it's closed there, bring it back with: {by_hand('resume', sid)}")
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
            turn = ", and its cut-off turn won't carry on" if unsent else ""
            self._wait_for_charles(sid, f"Relay couldn't start {chat_name(row)} again{turn}. Try again on the mini "
                                        f"with: {by_hand('resume', sid)}")
            return False
        if unsent:
            self._cut_short(self.db.get("sessions", sid) or row, unsent)
        if cut_off:
            self.queue_continue(sid, str(uuid.uuid4()))
        elif kept is not None:
            self.tell_kept(row, "end", kept)
        elif carry is False:
            self.tell_unanswered(row, "end")
        log.info("brought %s back under plan %s%s", sid, plan_id, " to carry on its turn" if cut_off else "")
        return True

    def close_idle(self, now: Optional[float] = None) -> list:
        """Close each chat window that has had no prompt or reply in Claude's apps for three days. Ending or
        archiving a chat there only disconnects it, so its program would run on. The program stops and the row
        rests, parked unless it never got going, and a resume by hand brings the conversation back. A turn under way
        is left alone, unless Charles stopped it in Claude's apps: by its mark, or, before Claude's first reply, which
        leaves none, by a screen showing Claude idle at its prompt. So is a chat a server runs, which ends with its
        server. Nothing closes while a transfer runs."""
        now = time.time() if now is None else now
        closed = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return closed
            for row in self.db.rows("sessions", "archived = 0 AND remote = 'window'", order="created"):
                state, quiet = row.get("state"), now - (row.get("last_activity") or 0)
                if state not in LIVE_STATES or quiet < IDLE_CLOSE_SECONDS:
                    continue
                if state in MID_TURN and self.turn_open(row):
                    if not self._idle_on_screen(row):
                        continue
                    set_state(self.db, row["id"], "idle")  # its turn is over, though no hook said so
                if not self.stop(row["id"]):
                    log.warning("close_idle: the program for %s wouldn't stop", row["id"])
                    continue
                self.tmux.kill_window(row["id"])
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
        with exclusive(self.cfg):
            rows = self.db.rows("sessions", "archived = 0", order="created")
            for row in self._caught_up(rows, gone):
                if row["remote"] == "server" and folder_of(row.get("cwd"), served) is None:
                    self._rest_ended(row)
                elif self._bring_back(row, now):
                    revived.append(row["id"])
        return revived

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
        self._rest(row, tell=not stopped)
        if stopped:
            self._wait_for_charles(row["id"], f"{chat_name(row)} stopped mid-turn because its folder was removed from "
                                              f"Relay. Bring it back on the mini with: {by_hand('resume', row['id'])}")

    # Prompts

    def queue_continue(self, session: str, prompt_id: str) -> dict:
        """Queue the continue message for deliver to paste, the one prompt Relay ever pastes. The same ID again
        returns it as it is, so a journal finished twice queues it once (continue_id)."""
        with self.db.transaction():
            existing = self.db.get("prompts", prompt_id)
            if existing is not None:
                return {"id": prompt_id, "status": existing["status"]}
            self.require(session)
            self.db.upsert("prompts", {"id": prompt_id, "session": session, "text": CONTINUE, "status": "queued",
                                       "created": time.time(), "sent": None, "delivered": None})
            self.db.add_event(session, "prompt.status", {"id": prompt_id, "status": "queued"})
        return {"id": prompt_id, "status": "queued"}

    def _transfer_unfinished(self) -> bool:
        return bool(self.db.rows("transfers", "finished IS NULL"))

    def deliver(self) -> list:
        """Paste the oldest queued continue message of each idle session: the only prompt Relay pastes, as a prompt the
        removed chat window queued fails at startup (fail_leftovers). A session at rest waits to be brought back by
        hand first. Skipped while a transfer runs: its continue messages send once their sessions are back. One is
        never pasted after a prompt of Charles's own (_moved_on)."""
        sent = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return sent
            self._confirm_sent(time.time())
            waiting = self.db.conn().execute(
                "SELECT session FROM prompts WHERE status = 'queued' AND text = ? GROUP BY session "
                "ORDER BY MIN(created)", (CONTINUE,)).fetchall()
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
                elif blocked and blocked != "remote":  # one whose Remote Control doesn't come on is watch_remote's
                    self._hold(row, blocked)
                if blocked:
                    continue
                queued = self.db.rows("prompts", "session = ? AND status = 'queued' AND text = ?", (sid, CONTINUE),
                                      order="created")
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

    def fail_leftovers(self) -> list:
        """Fail each prompt still queued or sent that isn't Relay's continue message: one the removed chat window
        queued, which Charles typed on a screen that no longer exists. Pasted days later, at a resume or a move, it
        would be work at a time he didn't choose. Run at startup. The prompts that failed."""
        with self.db.transaction():
            left = self.db.rows("prompts", "status IN ('queued', 'sent') AND (text IS NULL OR text != ?)", (CONTINUE,))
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
        waiting = self.db.rows("prompts", "session = ? AND status = 'queued' AND text = ?", (row["id"], CONTINUE))
        if waiting and (running or asked_since(row.get("transcript"), row.get("launched") or 0, ignore=CONTINUE)):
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
        held = self.db.rows("prompts", "session = ? AND status = 'queued' AND text = ?", (sid, CONTINUE))
        if not held:
            return
        for prompt in held:
            self._mark(prompt, "failed")
        log.warning("%s isn't at Claude's prompt (%s), so its continue message failed", sid, why)
        state = (f'Claude Code is asking "{why}" in its window' if why != "prompt"
                 else "its window isn't at Claude's prompt")
        self.db.add_event(None, "notice", {"level": "warn", "text": (
            f"Relay didn't carry on the cut-off turn in {chat_name(row)}: {state}. See it with: "
            f"{by_hand('attach', sid)}")})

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
                if reached is None or now - max(row["rc_pending"], reached) < self.rc_wait:
                    continue
                # What Claude Code last said of this run's Remote Control: in its transcript, else on its screen.
                said = (remote_said(row.get("transcript"), row["rc_pending"])[-1:] or [next(
                    (line.strip() for line in reversed(self.tmux.capture(sid, lines=0).splitlines())
                     if "Remote Control" in line or "/remote-control" in line), "")])[0]
                log.warning("Remote Control didn't start for %s within %.0f seconds: %s", sid, self.rc_wait,
                            said or "nothing said")
                continuing = self.db.rows("prompts", "session = ? AND status IN ('queued', 'sent') AND text = ?",
                                          (sid, CONTINUE))
                if not self.stop(sid, tell=False):  # its continue message, if it had one, fails with it: told here
                    log.warning("watch_remote: the program for %s wouldn't stop", sid)
                    continue
                self.tmux.kill_window(sid)
                self.db.upsert("sessions", {"id": sid, "rc_pending": None})
                set_state(self.db, sid, "stopped", error="remote_control")
                text = (f"Remote Control didn't start for {chat_name(row)}, so Relay stopped it there"
                        + (", and its cut-off turn won't carry on." if continuing else "."))
                if said:
                    text += f" Claude Code said: {_sentence(said[:200])}"
                text += f" Try again on the mini with: {by_hand('resume', sid)}"
                self._wait_for_charles(sid, text)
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
        self.tmux.send_keys(sid, "y", "Enter")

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
            if prompt["text"] == CONTINUE:
                self._cut_short(session, prompt, lost=True)

    def settle_sent(self, sid: str, tell: bool = True, stopped: Optional[str] = None) -> Optional[dict]:
        """The program a continue message was queued for has ended, been stopped (why Relay stopped it: `stopped`),
        or rested before the message was pasted: it fails, so nothing pastes it into a later program, long after the
        turn it was for, and Charles is told (_cut_short) unless the caller tells him itself. One pasted that the
        transcript has was delivered. The one that failed, if one did."""
        session = self.db.get("sessions", sid) or {"id": sid}  # a notice names it by its id at least
        failed = None
        for prompt in self.db.rows("prompts", "session = ? AND status IN ('queued', 'sent') AND text = ?",
                                   (sid, CONTINUE)):
            if prompt["status"] == "sent" and transcript_has(session.get("transcript"), prompt["text"]):
                self._mark(prompt, "delivered")
                continue
            self._mark(prompt, "failed")
            failed = prompt
        if failed is not None and tell:
            self._cut_short(session, failed, stopped)
        return failed

    def _cut_short(self, row: dict, prompt: dict, stopped: Optional[str] = None, lost: bool = False) -> None:
        """Tell Charles that a cut-off turn didn't carry on: the program its continue message waited for ended first,
        on its own, or as Relay stopped it, which `stopped` says why ("move", "restart" or "stop"), or the message was
        `lost` on its way to Claude Code. No second one is sent, as he may have moved on in that chat (Ruling 18); he
        can ask Claude himself."""
        cut = self._cut_by(prompt)
        if lost:
            ended = "Relay's continue message didn't reach Claude Code"
        elif stopped is None:
            ended = "Claude Code ended there" + (" again" if cut == "end" else "") + " before Relay could continue it"
        else:
            ended = ("Relay " + {"move": "moved", "restart": "restarted", "stop": "stopped"}[stopped] + " it"
                     + (" again" if stopped == cut else "") + " before it could continue")
        text = (f"Claude's reply in {chat_name(row)} was cut off"
                + {"move": " by the move", "restart": " by the restart", "end": ""}[cut]
                + f" and didn't carry on: {ended}. Ask Claude to continue if you still want it.")
        self.db.add_event(None, "notice", {"level": "warn", "text": text})

    def _cut_by(self, prompt: dict) -> str:
        """What cut off the turn a continue message was for: "move" or "restart" for one a transfer queued (its ID is
        continue_id's), else "end", for one queued when its program ended on its own (_bring_back)."""
        for journal in self.db.rows("transfers", "started <= ?", (prompt.get("created") or 0,), order="started DESC"):
            if continue_id(journal["id"], prompt["session"]) == prompt["id"]:
                return "restart" if (journal.get("data") or {}).get("relaunch") else "move"
        return "end"
