"""Sessions: interactive `claude` in Relay's tmux server, one window per session named after its ID, and prompt
delivery.

A session starts with `claude --session-id <id> --settings <overlay>` under its plan's folder, and comes back with
`claude --resume`. A Remote Control chat comes back with `claude --resume <id> --remote-control` in bypass, with the
Remote Control settings, in a window of its own. That window closes after three days without a prompt or a reply.
When a Remote Control chat's program ends with no SessionEnd, in a crash or a restart, the chat comes back if it was
live in the last day, and a turn it was cut off in carries on. Before any program starts for a session,
Relay confirms the last one is gone by its pid and start time, so one conversation never has two writers. A prompt
is pasted only into an idle session, once, and counts as delivered when Claude Code's own UserPromptSubmit hook
reports it; when that report doesn't come, the transcript is checked and you're asked rather than the prompt sent
again.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
from typing import Iterable, Iterator, Optional
import uuid

from Contracts.tmux_session import TmuxError, process_start_time
from Host import HostError, history
from Host.config import HostConfig
from Host.db import HostDB, LIVE_STATES, MID_TURN, rest_state, session_object, set_state
from Host.ingest import close_request, normalize, open_requests, strip_wrapper
from Host.overlay import write_overlay, write_rc_settings
from Host.plans import Plans, claude_command
from Host.tmux import HostTmux

log = logging.getLogger("relay.host")

PERMISSION_MODES = ("default", "acceptEdits", "plan")  # Relay's own sessions: never a mode that skips prompts
REMOTE_PERMISSION = "bypassPermissions"  # every Remote Control chat, as Charles chose
MODEL = re.compile(r"[A-Za-z0-9._\[\]-]{1,80}")
SETTLE_SECONDS = 1.0     # a session that just went idle gets this long before a paste (contract C1)
CONFIRM_SECONDS = 20.0   # how long a pasted prompt waits for UserPromptSubmit before the transcript is checked
HELD_RETRY_SECONDS = 30.0  # how often a message to a conversation open elsewhere checks again
PROMPT_LIMIT = 500_000
TERMINAL_LINES = 200
TRANSCRIPT_TAIL = 4 * 1024 * 1024
IDLE_CLOSE_SECONDS = 3 * 86400  # a chat window with no prompt or reply for this long is closed
REVIVE_SECONDS = 24 * 3600      # a Remote Control chat live this recently comes back when its program ends
REVIVE_AGAIN_SECONDS = 5 * 60   # one that ends again this soon after coming back waits for Resume, so it can't loop
CONTINUE = ("Continue from where the previous turn stopped. Read the saved conversation and existing tool results "
            "before repeating any action.")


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


def _inside(path: Optional[str], folders: list) -> bool:
    """Whether the path is one of the folders or inside one, as a chat in a server's worktree is."""
    if not path:
        return False
    path = Path(path).resolve()
    return any(path == folder or folder in path.parents for folder in folders)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def transcript_has(path: Optional[str], text: str) -> bool:
    """Whether the conversation's transcript holds this prompt as a user message. Claude Code calls the format
    internal, so this reads only `type` and `message.content`."""
    if not path:
        return False
    try:
        with open(path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - TRANSCRIPT_TAIL))
            lines = stream.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    target = normalize(text)
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        message = row.get("message") if isinstance(row, dict) and row.get("type") == "user" else None
        if isinstance(message, dict) and normalize(strip_wrapper(_text_of(message.get("content")))) == target:
            return True
    return False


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
        # Imported conversations another Claude on the mini has open, and when Relay last found them so.
        self._held_elsewhere: dict = {}

    # Rows

    def require(self, sid: str) -> dict:
        row = self.db.get("sessions", sid) if isinstance(sid, str) else None
        if row is None:
            raise HostError(f"There's no session {sid}.", 404)
        return row

    def timeline(self, sid: str, before: Optional[int] = None, limit: int = 200) -> tuple:
        """A page of a session's timeline, oldest first, and whether older events remain. An imported conversation's
        turns from before Relay first ran it come from Claude Code's record, numbered below every live event."""
        row = self.require(sid)
        recorded = self._recorded(row)
        if before is not None and before <= 0:
            return history.page(recorded, before, limit)
        live, more = self.db.session_events(sid, before, limit)
        if more or not recorded:
            return live, more or bool(recorded)
        earlier, more = history.page(recorded, None, limit - len(live))
        return earlier + live, more

    def _recorded(self, row: dict) -> list:
        """An imported conversation's events from its record, up to when Relay first ran it."""
        path = row.get("transcript")
        if not row.get("imported") or not path or not os.path.isfile(path):
            return []
        until = row.get("history_until")
        return [e for e in history.read(Path(path)).events if until is None or e["t"] < until]

    def holder(self, claude_id: str) -> Optional[int]:
        """The pid of another program on the mini that has this conversation open, if one does."""
        try:
            listing = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        for line in listing.splitlines():
            pid, _, args = line.strip().partition(" ")
            if claude_id in args and "claude" in args and pid.isdigit() and int(pid) != os.getpid():
                return int(pid)
        return None

    def objects(self) -> list:
        return [session_object(r) for r in self.db.rows("sessions", "archived = 0", order="created")]

    # Programs

    def create(self, cwd, plan: Optional[str] = None, model: Optional[str] = None,
               permission_mode: Optional[str] = None) -> str:
        """Start a new session in a project folder, on the given plan or the current one."""
        folder = Path(os.path.expanduser(str(cwd))) if cwd else None
        if folder is None or not folder.is_dir():
            raise HostError(f"{cwd} isn't a folder on the mini.", 400)
        if permission_mode is not None and permission_mode not in PERMISSION_MODES:
            raise HostError("The permission mode is one of " + ", ".join(PERMISSION_MODES) + ".", 400)
        if model is not None and not MODEL.fullmatch(str(model)):
            raise HostError("That model name has characters Claude Code doesn't use.", 400)
        with exclusive(self.cfg):
            plan_id = plan or self.plans.current()
            if plan_id is None:
                raise HostError("Add a plan first: python3 -m Host plans add <id> <label>.", 409)
            self.plans.require(plan_id)
            sid = str(uuid.uuid4())
            now = time.time()
            # The row comes first, so ingest knows the session when its first hook arrives.
            self.db.upsert("sessions", {"id": sid, "plan": plan_id, "cwd": str(folder.resolve()), "title": None,
                                        "state": "starting", "created": now, "updated": now, "transcript": None,
                                        "model": model, "permission_mode": permission_mode, "pid": None,
                                        "pid_start": None, "archived": 0})
            self.db.add_event(sid, "session.created", {"session": session_object(self.db.get("sessions", sid))})
            self._launch(sid, plan_id)
        return sid

    def resume(self, sid: str, plan: Optional[str] = None) -> None:
        """Start a stopped or parked session's program again: `claude --resume` in its own window, under the given
        plan or the current one, with Remote Control for a Remote Control chat. Refused while a program still runs
        for it."""
        with exclusive(self.cfg):
            row = self.require(sid)
            if row.get("archived"):
                raise HostError("This session is archived.", 409)
            if self.running(row):
                raise HostError("This session's program is still running.", 409)
            plan_id = plan or self.plans.current() or row.get("plan")
            if row.get("remote"):
                self.resume_remote(sid, plan_id)
            else:
                self._launch(sid, plan_id)

    def resume_remote(self, sid: str, plan_id: str) -> None:
        """Bring a Remote Control chat back in a window of its own under the plan, so it carries on in that account's
        Claude apps. The caller has made sure its old program is gone: Resume, or a move once the servers stop."""
        with exclusive(self.cfg):
            self._launch(sid, plan_id, remote=True)

    def _launch(self, sid: str, plan_id: str, remote: bool = False) -> None:
        row = self.require(sid)
        if row.get("imported"):
            self._claim_imported(row)
        plan_dir = Path(self.plans.require(plan_id)["config"])
        self.plans.trust(plan_dir, row["cwd"])
        transcript = row.get("transcript")
        claude_id = Path(transcript).stem if transcript else sid  # a /clear moves the conversation to a new ID
        resume = bool(transcript) and Path(transcript).exists()
        args = ["--resume" if resume else "--session-id", claude_id]
        if remote:
            args += ["--remote-control", "--permission-mode", REMOTE_PERMISSION,
                     "--settings", str(self.cfg.rc_settings)]
            if not self.cfg.rc_settings.exists():
                write_rc_settings(self.cfg)
        else:
            args += ["--settings", str(self.cfg.overlay)]
            if not self.cfg.overlay.exists():
                write_overlay(self.cfg)
        # The model it last ran with, and a Remote Control chat's effort, so it comes back as they were chosen.
        if row.get("model"):
            args += ["--model", row["model"]]
        if remote and row.get("effort"):
            args += ["--effort", row["effort"]]
        if not remote and row.get("permission_mode") in PERMISSION_MODES:
            args += ["--permission-mode", row["permission_mode"]]
        argv = claude_command(self.cfg, plan_dir, args, extra_env={"RELAY_SESSION": sid})
        self.tmux.ensure_server()
        # Starting, with this moment as `updated`, before the program runs: hooks from the program it replaces are
        # older than this, so ingest can tell them from the new program's.
        set_state(self.db, sid, "starting")
        self.db.upsert("sessions", {"id": sid, "plan": plan_id, "updated": time.time(),
                                    **({"remote": "window"} if remote else {})})
        try:
            pid = self.tmux.open(sid, argv, Path(row["cwd"]))
        except (TmuxError, OSError) as error:
            set_state(self.db, sid, "stopped", error="start_failed")
            raise HostError(f"Couldn't start Claude Code for this session: {error}", 500) from error
        self.db.upsert("sessions", {"id": sid, "pid": pid, "pid_start": process_start_time(pid) if pid else None})

    def _claim_imported(self, row: dict) -> None:
        """Refuse a conversation another Claude has open, so one record never has two writers; tell its timeline
        once. The first time Relay runs it, the hooks take over its history from that moment."""
        sid = row["id"]
        transcript = row.get("transcript")
        holder = self.holder(Path(transcript).stem if transcript else sid)
        if holder:
            if sid not in self._held_elsewhere:
                self.db.add_event(sid, "notice", {"level": "warn", "text": (
                    "This conversation is open in another Claude on the mini, so Relay can't continue it yet. "
                    "Your message goes out once it's closed there.")})
            self._held_elsewhere[sid] = time.time()
            raise HostError("This conversation is open in another Claude on the mini. Close it there first.", 409)
        self._held_elsewhere.pop(sid, None)
        if row.get("history_until") is None:
            self.db.upsert("sessions", {"id": sid, "history_until": time.time()})

    def running(self, row: dict) -> bool:
        """Whether a program runs for the session: its window's, or the one Relay recorded (same pid and start). A
        chat a Remote Control server started runs inside that server, out of Relay's sight, so its hooks say."""
        if row.get("remote") == "server":
            return row.get("state") in LIVE_STATES
        if self.tmux.alive(row["id"]):
            return True
        return self._recorded_alive(row)

    @staticmethod
    def _recorded_alive(row: dict) -> bool:
        pid, started = row.get("pid"), row.get("pid_start")
        return bool(pid and started and process_start_time(pid) == started)

    def stop(self, sid: str, timeout: float = 10.0) -> bool:
        """Stop the session's program and confirm it's gone: SIGTERM to its process group, SIGKILL after `timeout`,
        then the pid and start time Relay recorded are checked too. False if anything survived."""
        with exclusive(self.cfg):
            row = self.require(sid)
            if not self.tmux.stop(sid, timeout=timeout):
                return False
            if self._recorded_alive(row):
                self._kill_recorded(row, timeout)
                if self._recorded_alive(row):
                    return False
            self.db.upsert("sessions", {"id": sid, "pid": None, "pid_start": None})
            for request in open_requests(self.db, sid):
                close_request(self.db, self.cfg, request)
            set_state(self.db, sid, rest_state(row.get("state")))
            return True

    @staticmethod
    def _kill_recorded(row: dict, timeout: float) -> None:
        """The recorded program outlived its window (a tmux server that went away): stop its group directly."""
        for sig, wait in ((signal.SIGTERM, timeout), (signal.SIGKILL, 5.0)):
            try:
                os.killpg(row["pid"], sig)
            except ProcessLookupError:
                return
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                if not Sessions._recorded_alive(row):
                    return
                time.sleep(0.05)

    def interrupt(self, sid: str) -> None:
        """Escape, as in the terminal: Claude Code stops the turn and waits for the next prompt."""
        row = self.require(sid)
        if not self.tmux.alive(sid):
            raise HostError("This session has no program running.", 409)
        self.tmux.send_keys(sid, "Escape")
        if row.get("state") in MID_TURN:
            for request in open_requests(self.db, sid):  # Escape dismisses a dialog too
                close_request(self.db, self.cfg, request)
            set_state(self.db, sid, "idle")  # Claude Code sends no Stop for an interrupted turn

    def terminal(self, sid: str) -> str:
        self.require(sid)
        if self.tmux.window(sid) is None:
            return ""
        return self.tmux.capture(sid, lines=TERMINAL_LINES)

    def reap(self) -> list:
        """Sessions whose program has ended without a hook saying so (a crash, a restart of the mini). A Remote
        Control chat window comes back, as _bring_back says. The others rest: idle ones are parked, mid-turn ones
        stopped, and nothing is resent to them on its own. The sessions that rested."""
        ended = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held:
                return ended
            now = time.time()
            gone = [row for row in self.db.rows("sessions", "archived = 0")
                    if row.get("state") in LIVE_STATES and not self.running(row)]
            for row in self._caught_up(gone):
                if row.get("remote") == "window" and self._bring_back(row, now):
                    continue
                self._rest(row)
                ended.append(row["id"])
        return ended

    def _caught_up(self, rows: list) -> list:
        """These rows as they are once the spool has been read, the ones still live. A chat ended normally, by /exit
        from the phone say, ran SessionEnd before its program went: read now, that rests it, so the end isn't taken
        for a crash."""
        if not rows or self.sync is None:
            return rows
        self.sync()
        fresh = [self.db.get("sessions", row["id"]) for row in rows]
        return [row for row in fresh if row is not None and row.get("state") in LIVE_STATES]

    def _rest(self, row: dict) -> None:
        """A session whose program ended without a hook saying so: parked if it was idle, or stopped mid-turn, and
        you're told."""
        state = rest_state(row.get("state"))
        self.db.upsert("sessions", {"id": row["id"], "pid": None, "pid_start": None})
        for request in open_requests(self.db, row["id"]):
            close_request(self.db, self.cfg, request)
        set_state(self.db, row["id"], state)
        if state == "stopped":
            where = row.get("title") or os.path.basename(row.get("cwd") or "") or row["id"]
            self.db.add_event(row["id"], "notice", {
                "text": f"Claude Code stopped mid-turn in {where}. Choose Resume to start it again.",
                "level": "warn"})

    def mid_turn(self, row: dict) -> bool:
        """Whether the session is in the middle of a turn: running, waiting on you or failed partway, or with a
        pasted prompt not yet confirmed, which may have started one."""
        return row.get("state") in ("running", "needs_you", "error") or bool(
            self.db.rows("prompts", "session = ? AND status = 'sent'", (row["id"],)))

    def _bring_back(self, row: dict, now: float) -> bool:
        """Start again, in a window of its own under the current plan, a Remote Control chat whose program ended
        without a SessionEnd, if it was live in the last day. One cut off mid-turn gets the continue message, as after
        a move. One that ended again within minutes of coming back isn't brought back again, so a crash can't loop:
        it rests until Resume. Nothing comes back on its own while a transfer runs, which carries what it moves. True
        once it's started."""
        sid, plan_id = row["id"], self.plans.current()
        if plan_id is None or self._transfer_unfinished() or now - (row.get("updated") or 0) > REVIVE_SECONDS:
            return False
        since = now - (row.get("revived") or 0)
        if since < REVIVE_AGAIN_SECONDS:
            log.warning("%s ended again %.0f seconds after it came back, so it waits for Resume", sid, since)
            return False
        cut_off = self.mid_turn(row)
        self.settle_sent(sid)  # its program is gone: a prompt it never got goes back in the queue
        try:
            self.resume_remote(sid, plan_id)
        except HostError as error:
            log.warning("couldn't bring %s back: %s", sid, error)
            return False
        self.db.upsert("sessions", {"id": sid, "revived": now})
        if cut_off:
            self.queue_prompt(sid, str(uuid.uuid4()), CONTINUE)
        log.info("brought %s back under plan %s%s", sid, plan_id, " to carry on its turn" if cut_off else "")
        return True

    def close_idle(self, now: Optional[float] = None) -> list:
        """Close each chat window that has had no prompt or reply for three days. Ending or archiving a chat in
        Claude's apps only disconnects it, so its program would run on. The program stops and the row rests, parked
        unless it never got going, and Resume brings the conversation back. A chat mid-turn is left alone, and so is
        one a server runs, which ends with its server. Nothing closes while a transfer runs."""
        now = time.time() if now is None else now
        closed = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return closed
            for row in self.db.rows("sessions", "archived = 0 AND remote = 'window'", order="created"):
                state, quiet = row.get("state"), now - (row.get("updated") or 0)
                if state not in LIVE_STATES or state in MID_TURN or quiet < IDLE_CLOSE_SECONDS:
                    continue
                if not self.stop(row["id"]):
                    log.warning("close_idle: the program for %s wouldn't stop", row["id"])
                    continue
                self.tmux.kill_window(row["id"])
                closed.append(row["id"])
        return closed

    def revive(self, now: Optional[float] = None, restarted: Iterable[str] = ()) -> list:
        """After a restart: the Remote Control chats whose programs ended while the host was down, each chat window
        whose program no longer runs and each chat a server ran in one of the `restarted` folders, whose server had
        to be started because none was running. A server's chats are known only by their hooks, and a server that
        went down with the mini sent none. Each comes back as _bring_back says, or rests, and Resume brings an older
        one back by hand. The chats that came back."""
        now = time.time() if now is None else now
        ended = [Path(folder).resolve() for folder in restarted]

        def gone(row: dict) -> bool:
            if row.get("state") not in LIVE_STATES:
                return False
            if row["remote"] == "server":
                return _inside(row.get("cwd"), ended)  # else its server still runs, and the chat with it
            return not self.running(row)

        revived = []
        with exclusive(self.cfg):
            rows = self.db.rows("sessions", "archived = 0 AND remote IS NOT NULL", order="created")
            for row in self._caught_up([row for row in rows if gone(row)]):
                if self._bring_back(row, now):
                    revived.append(row["id"])
                else:
                    self._rest(row)
        return revived

    # Prompts

    def queue_prompt(self, session: str, prompt_id: str, text: str) -> dict:
        """Queue a prompt. The same ID again returns the prompt as it is, so a retried POST is never sent twice."""
        if not isinstance(prompt_id, str) or not prompt_id.strip() or len(prompt_id) > 200:
            raise HostError("A prompt needs its own id.", 400)
        if not isinstance(text, str) or not text.strip():
            raise HostError("A prompt needs some text.", 400)
        if len(text) > PROMPT_LIMIT:
            raise HostError("That prompt is too long to paste.", 400)
        with self.db.transaction():
            existing = self.db.get("prompts", prompt_id)
            if existing is not None:
                return {"id": prompt_id, "status": existing["status"]}
            row = self.require(session)
            if row.get("archived"):
                raise HostError("This session is archived.", 409)
            self.db.upsert("prompts", {"id": prompt_id, "session": session, "text": text, "status": "queued",
                                       "created": time.time(), "sent": None, "delivered": None})
            self.db.add_event(session, "prompt.status", {"id": prompt_id, "status": "queued"})
        return {"id": prompt_id, "status": "queued"}

    def _transfer_unfinished(self) -> bool:
        return bool(self.db.rows("transfers", "finished IS NULL"))

    def deliver(self) -> list:
        """Paste the oldest queued prompt of each idle session, and start a parked session of Relay's own that has
        one waiting. Skipped while a transfer runs: its prompts send once their sessions are back."""
        sent = []
        with exclusive(self.cfg, blocking=False) as held:
            if not held or self._transfer_unfinished():
                return sent
            self._confirm_sent(time.time())
            waiting = self.db.conn().execute(
                "SELECT session FROM prompts WHERE status = 'queued' GROUP BY session ORDER BY MIN(created)").fetchall()
            for (sid,) in waiting:
                row = self.db.get("sessions", sid)
                if row is None or row.get("archived"):
                    continue
                if row.get("state") == "parked":
                    if row.get("remote"):
                        continue  # a Remote Control chat at rest starts again by Resume, not on a waiting prompt
                    if time.time() - self._held_elsewhere.get(sid, 0.0) < HELD_RETRY_SECONDS:
                        continue
                    try:
                        self.resume(sid)
                    except HostError as error:
                        log.warning("deliver: couldn't start parked session %s: %s", sid, error)
                    continue
                if row.get("state") not in ("idle", "error") or time.time() - (row.get("updated") or 0) < self.settle:
                    continue
                if self.db.rows("prompts", "session = ? AND status = 'sent'", (sid,)) or not self.tmux.alive(sid):
                    continue
                prompt = self.db.rows("prompts", "session = ? AND status = 'queued'", (sid,), order="created")[0]
                try:
                    self.tmux.paste(sid, prompt["text"])
                    self.tmux.enter(sid)
                except TmuxError as error:
                    log.warning("deliver: paste into %s failed: %s", sid, error)
                    continue
                self.db.upsert("prompts", {"id": prompt["id"], "status": "sent", "sent": time.time()})
                self.db.add_event(sid, "prompt.status", {"id": prompt["id"], "status": "sent"})
                if prompt["text"].lstrip().startswith("/"):
                    # Claude Code runs a slash command itself, with no UserPromptSubmit to confirm it.
                    self._mark(prompt, "delivered")
                sent.append(prompt["id"])
        return sent

    def _mark(self, prompt: dict, status: str) -> None:
        fields = {"id": prompt["id"], "status": status}
        if status == "delivered":
            fields["delivered"] = time.time()
        self.db.upsert("prompts", fields)
        self.db.add_event(prompt["session"], "prompt.status", {"id": prompt["id"], "status": status})

    def _confirm_sent(self, now: float) -> None:
        """A pasted prompt Claude Code hasn't reported: delivered if the transcript has it, else failed, and you're
        told. It is never pasted again on its own."""
        for prompt in self.db.rows("prompts", "status = 'sent' AND sent < ?", (now - self.confirm_seconds,)):
            session = self.db.get("sessions", prompt["session"]) or {}
            if transcript_has(session.get("transcript"), prompt["text"]):
                self._mark(prompt, "delivered")
                continue
            self._mark(prompt, "failed")
            where = session.get("title") or os.path.basename(session.get("cwd") or "") or prompt["session"]
            self.db.add_event(prompt["session"], "notice", {
                "text": f"A prompt to {where} didn't reach Claude Code. Check the terminal, then send it again.",
                "level": "warn"})

    def settle_sent(self, sid: str) -> None:
        """After the session's program is confirmed gone: a sent prompt the transcript has was delivered; one it
        doesn't have never reached Claude, so it goes back in the queue for the next program."""
        for prompt in self.db.rows("prompts", "session = ? AND status = 'sent'", (sid,)):
            session = self.db.get("sessions", sid) or {}
            self._mark(prompt, "delivered" if transcript_has(session.get("transcript"), prompt["text"]) else "queued")
