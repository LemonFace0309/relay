"""The release test: before Relay uses a new Claude Code, the release on trial must still do everything Relay relies
on, under the current plan, with Haiku, in the check folder (cfg.check_root). The steps, in order:
1. server: a Remote Control server starts there and serves (Host.servers.serving), its "Enable Remote Control?"
   answered as Relay's servers answer it.
2. chat: a chat with --remote-control shows Claude's prompt box, its transcript records Remote Control as active since
   it started, it replies to a prompt, and its status line reports usage. Then a turn is stopped with Escape, once its
   reply has begun and while the footer says it's under way (an earlier Escape leaves no mark), and Claude Code's stop
   mark must reach the transcript and the footer go back to idle.
3. move, only when another plan has room by the test a move by hand uses (Plans.no_room): the chat resumes under it
   with --remote-control, its transcript records Remote Control as active again, and it remembers a word it was told.
4. usage: /usage in an idle claude, typed as the usage probe types it, reads every window the chat's status line
   reported, each with its reset time.

Each step has `timeout` seconds. Nothing is typed into a window before Claude's prompt box is up there. The check's
programs run with settings of its own: no Relay hooks, so Relay never adopts its chats, and a status line that spools
under the check's folder, where ingest never reads. Each runs in a window named check-*, stopped and closed, its
programs gone, as soon as its step is over, and in any case before run returns. The chat's transcript is then
deleted, so no "Relay release check" chat stays in the resume lists. One check runs at a time, and each starts by
ending whatever a check that died left. It takes neither Servers.lock nor the exclusive lock: it runs on a thread of
its own while the daemon goes on.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import glob
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import time
from typing import NamedTuple, Optional
import uuid

from Contracts.tmux_session import TmuxError
from Host import HostError
from Host.config import HostConfig
from Host.ingest import number, usage_from
from Host.overlay import hook_command
from Host.plans import Plans, claude_command
from Host.screen import BYPASS_FOOTER, prompt_up, turn_under_way
from Host.servers import DEAD, ENABLE_PROMPT, STOP_GRACE, family_of, server_args, serving, wait_out
from Host.tmux import HostTmux
from Host.transcripts import REMOTE_ACTIVE, remote_said, reply_blocks, turn_stopped
from Host.usage_probe import SETTINGS as IDLE_SETTINGS, UsageProbe
from storage import atomic_json  # Engine/storage.py

log = logging.getLogger("relay.host")

CheckResult = NamedTuple("CheckResult", [("passed", bool), ("step", Optional[str]), ("detail", str)])

STEPS = ("server", "chat", "move", "usage")
NAME = "Relay release check"  # the check's chats, and any its server starts, as Claude's apps list them
MODEL = "haiku"
PREFIX = "check-"
SERVER, CHAT, MOVED, IDLE = "check-server", "check-chat", "check-move", "check-usage"
SETTLE = 1.0        # once Claude's prompt box first shows, for its input to be ready, as the usage probe waits
POLL = 0.1
STOP_SECONDS = 10.0  # for a chat's program to end on SIGTERM, before SIGKILL
REMEMBER = "Remember this word for later: {word}. Reply with just OK."
# A turn that runs long once its reply has begun: a tool call that takes twenty seconds. Claude Code refuses a
# foreground `sleep`, so it's a ping.
STOP = "Run `ping -c 20 127.0.0.1` in the shell and wait for it to finish, then reply with just: done."
RECALL = "What word did I ask you to remember? Reply with just that word."
WINDOWS = {"fiveHour": "the session window", "sevenDay": "the weekly window"}


def unread(reported: dict, read: Optional[dict]) -> list:
    """The usage windows the status line reported that /usage didn't read with a percentage and a reset time."""
    return [name for name in WINDOWS if reported.get(name)
            and not ((read or {}).get(name) or {}).get("resetsAt")]


def _texts(blocks: list) -> list:
    return [str(b.get("text")) for b in blocks if b.get("type") == "text" and str(b.get("text") or "").strip()]


class _Run:
    """One check's own: the release on trial, the plans, the chat it starts and what the chat's status line said."""

    def __init__(self, binary: str, plan: dict, other: Optional[dict]):
        self.binary = binary
        self.plan = plan
        self.other = other
        self.chat = str(uuid.uuid4())
        self.word = secrets.token_hex(4)
        self.reported: Optional[dict] = None


class ReleaseCheck:
    def __init__(self, cfg: HostConfig, tmux: HostTmux, plans: Plans, timeout: float = 60.0):
        self.cfg = cfg
        self.tmux = tmux
        self.plans = plans
        self.timeout = float(timeout)  # for each step
        self.settle = SETTLE
        self.folder = cfg.check_root / "release-check"  # its settings, its status line's spool, its lock
        self.settings = self.folder / "settings.json"
        self.chats = self.folder / "chats"  # the session ID of each chat it starts, so its transcript can go

    def run(self, binary: str, plan_id: str) -> CheckResult:
        """Try the release at `binary` under the plan, step by step. It passes only if every step does; otherwise
        the first that failed is named, with what didn't happen."""
        plan = self.plans.require(plan_id)
        other = self._other_plan(plan_id)
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._alone():
            self._end_all(binary)  # what a check that died left
            run = _Run(binary, plan, other)
            try:
                atomic_json(self.settings, self._settings())
                for step in STEPS:
                    if step == "move" and other is None:
                        continue
                    failed = self._step(step, run)
                    if failed:
                        log.info("release check of %s failed at %s: %s", binary, step, failed)
                        return CheckResult(False, step, failed)
            finally:
                self._end_all(binary)
        log.info("release check of %s passed", binary)
        if other is None:
            return CheckResult(True, None, "The server, chat and usage steps passed. The move wasn't tried: no "
                                           "other plan is signed in with room.")
        return CheckResult(True, None, "The server, chat, move and usage steps passed.")

    def _settings(self) -> dict:
        """The check's own settings: Relay's status line, spooling under the check's folder, and no hooks."""
        statusline = hook_command(self.cfg, "statusline", root=self.folder / "statusline")
        return {"statusLine": {"type": "command", "command": statusline}, "skipDangerousModePermissionPrompt": True,
                "autoContinueAtUsageLimit": False}

    def _other_plan(self, plan_id: str) -> Optional[dict]:
        """The first other plan a move by hand would take (Plans.no_room), or None."""
        return next((row for row in self.plans.rows()
                     if row["id"] != plan_id and self.plans.no_room(row) is None), None)

    @contextmanager
    def _alone(self):
        """One check at a time, across threads and processes: a lock on a file of the check's own."""
        fd = os.open(str(self.folder / "lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing drops the lock

    def _step(self, step: str, run: _Run) -> Optional[str]:
        """What didn't happen in the step, or None when it passed. Its windows close either way."""
        deadline = time.monotonic() + self.timeout
        try:
            failed = getattr(self, "_" + step)(run, deadline)
        except (HostError, TmuxError, OSError, subprocess.SubprocessError) as error:
            failed = f"The check couldn't go on: {error}"
        stuck = self._close_windows(run.binary)
        if stuck and not failed:
            failed = f"What ran in {', '.join(stuck)} wouldn't stop."
        return failed

    # The steps

    def _server(self, run: _Run, deadline: float) -> Optional[str]:
        self._open(run, SERVER, run.plan, server_args("same-dir", self.settings, NAME))
        answered = False
        while True:
            screen = self.tmux.capture(SERVER, lines=0, join=True)
            if serving(screen):
                return None
            if self.tmux.pane_dead(SERVER):
                return "The server stopped before it served." + self._said(SERVER)
            if ENABLE_PROMPT in screen and not answered:  # as Relay's servers answer it, the first time for a plan
                answered = True
                self.tmux.send_keys(SERVER, "y", "Enter")
            if time.monotonic() >= deadline:
                return f"The server didn't connect within {self._limit()}."
            time.sleep(POLL)

    def _chat(self, run: _Run, deadline: float) -> Optional[str]:
        with open(self.chats, "a") as record:  # first, so a check that dies still knows to delete its transcript
            record.write(run.chat + "\n")
        launched = self._open(run, CHAT, run.plan, self._chat_args("--session-id", run.chat))
        if not self._ready(CHAT, deadline):
            return f"The chat didn't show Claude's prompt box within {self._limit()}." + self._said(CHAT)
        path = self._until(lambda: self._active(run.plan, run.chat, launched), deadline)
        if not path:
            return (f"The chat didn't record Remote Control as active within {self._limit()}."
                    + self._recorded(run.plan, run.chat, launched))
        remember = REMEMBER.format(word=run.word)
        if not self._type(CHAT, remember, deadline):
            return f"Claude's prompt box wasn't up for the chat's first prompt within {self._limit()}."
        if not self._until(lambda: _texts(reply_blocks(path, remember)), deadline):
            return f"The chat didn't reply within {self._limit()}."
        run.reported = self._until(lambda: self._status_usage(run.chat), deadline)
        if not run.reported:
            return f"The chat's status line didn't report usage within {self._limit()}."
        if not self._until(lambda: self._idle(CHAT), deadline):
            return f"Claude's footer still said the chat's first turn was under way after {self._limit()}."
        if not self._type(CHAT, STOP, deadline):
            return f"Claude's prompt box wasn't up for the chat's second prompt within {self._limit()}."
        if not self._until(lambda: reply_blocks(path, STOP), deadline):
            return f"The chat didn't start replying to its second prompt within {self._limit()}."
        if not self._until(lambda: turn_under_way(self.tmux.capture(CHAT, lines=0)), deadline):
            return "Claude's footer didn't say the chat's second turn was under way, so it wasn't stopped."
        self.tmux.send_keys(CHAT, "Escape")
        if not self._until(lambda: turn_stopped(path), deadline):
            return f"Escape didn't leave Claude Code's stop mark in the transcript within {self._limit()}."
        if not self._until(lambda: self._idle(CHAT), deadline):
            return f"Claude's footer still said the stopped turn was under way after {self._limit()}."
        return None

    def _move(self, run: _Run, deadline: float) -> Optional[str]:
        """The chat comes back under the other plan. Its program ended with the step before, as each step's windows
        close, so the conversation never has two."""
        where = run.other.get("label") or run.other["id"]
        launched = self._open(run, MOVED, run.other, self._chat_args("--resume", run.chat))
        if not self._ready(MOVED, deadline):
            return (f"The chat resumed under {where} didn't show Claude's prompt box within {self._limit()}."
                    + self._said(MOVED))
        path = self._until(lambda: self._active(run.other, run.chat, launched), deadline)
        if not path:
            return (f"The chat resumed under {where} didn't record Remote Control as active within "
                    f"{self._limit()}." + self._recorded(run.other, run.chat, launched))
        if not self._type(MOVED, RECALL, deadline):
            return f"Claude's prompt box wasn't up for the resumed chat's prompt within {self._limit()}."

        def answered() -> list:
            """Its reply, once it names the word or its turn is over."""
            texts = _texts(reply_blocks(path, RECALL))
            done = any(run.word in text.lower() for text in texts) or (texts and self._idle(MOVED))
            return texts if done else []
        texts = self._until(answered, deadline)
        if not texts:
            return f"The chat resumed under {where} didn't reply within {self._limit()}."
        if not any(run.word in text.lower() for text in texts):
            return f"The chat resumed under {where} didn't remember the word it was told. It said: {texts[-1][:200]}"
        return None

    def _usage(self, run: _Run, deadline: float) -> Optional[str]:
        self._open(run, IDLE, run.plan, ["--settings", IDLE_SETTINGS])  # as the usage probe runs its claude
        if not self._ready(IDLE, deadline, footer=None):
            return f"The idle claude didn't show Claude's prompt box within {self._limit()}." + self._said(IDLE)
        probe = UsageProbe(self.plans.db, self.cfg, self.tmux, self.plans)
        probe.panel_wait = max(0.0, deadline - time.monotonic())
        usage = probe.ask(IDLE, time.time())
        if usage is None:
            return f"/usage didn't show fresh numbers for the plan within {self._limit()}."
        missing = unread(run.reported, usage)
        if missing:
            return (f"/usage didn't show {' or '.join(WINDOWS[name] for name in missing)} with a reset time, though "
                    "the chat's status line reported it.")
        return None

    # Windows

    def _chat_args(self, how: str, session: str) -> list:
        """A chat of the check's own: Remote Control on, named for the check, on Haiku, in bypass."""
        return [how, session, "--remote-control", "--name", NAME, "--model", MODEL,
                "--permission-mode", "bypassPermissions", "--settings", str(self.settings)]

    def _open(self, run: _Run, window: str, plan: dict, args: list) -> float:
        """Start the release on trial in the window, under the plan, in the check folder. When it started."""
        plan_dir = Path(plan["config"])
        self.plans.trust(plan_dir, self.cfg.check_root)
        started = time.time()
        self.tmux.open(window, claude_command(self.cfg, plan_dir, args, binary=run.binary), self.cfg.check_root)
        return started

    def _ready(self, window: str, deadline: float, footer: Optional[tuple] = BYPASS_FOOTER) -> bool:
        """Whether Claude's prompt box came up in the window, in bypass unless `footer` says otherwise. Once it has,
        its input gets a moment."""
        screen = lambda: self.tmux.capture(window, lines=0)
        self._until(lambda: prompt_up(screen(), footer) or self.tmux.pane_dead(window), deadline)
        if not prompt_up(screen(), footer):
            return False
        time.sleep(self.settle)
        return True

    def _type(self, window: str, text: str, deadline: float) -> bool:
        """Paste the prompt and press Enter, as Relay delivers one, once Claude's prompt box is up."""
        if not self._until(lambda: prompt_up(self.tmux.capture(window, lines=0)), deadline):
            return False
        self.tmux.paste(window, text)
        self.tmux.enter(window)
        return True

    def _idle(self, window: str) -> bool:
        screen = self.tmux.capture(window, lines=0)
        return prompt_up(screen) and not turn_under_way(screen)

    def _said(self, window: str) -> str:
        """The window's last line, other than tmux's note of an ended program, to quote in a detail. Read with the
        lines above the screen: tmux scrolls an ended program's last words up there to write its note."""
        lines = [line.strip() for line in self.tmux.capture(window, join=True).splitlines()
                 if line.strip() and not DEAD.match(line.strip())]
        return f" Its screen ended: {lines[-1][:200]}" if lines else ""

    def _close_windows(self, binary: str) -> list:
        """Stop the program in each check window and close it, its programs gone: the server on Ctrl-C, as Relay
        stops its own, with STOP_GRACE for it and the chats it started; the others on SIGTERM. The windows that
        wouldn't stop."""
        stuck = []
        for window in sorted(name for name in self.tmux.windows() if name.startswith(PREFIX)):
            try:
                if not self._close(window, binary):
                    stuck.append(window)
            except (TmuxError, OSError, subprocess.SubprocessError) as error:
                log.warning("release check: couldn't stop %s: %s", window, error)
                stuck.append(window)
        return stuck

    def _close(self, window: str, binary: str) -> bool:
        if window == SERVER and self.tmux.alive(window):
            family = family_of(self.tmux, window, binary)
            if family is not None:
                self.tmux.send_keys(window, "C-c")
                return wait_out(self.tmux, window, time.monotonic() + STOP_GRACE, family, "the release check",
                                STOP_GRACE)
            # Its chats can't be listed, so whatever runs in its window is ended.
        if not self.tmux.stop(window, timeout=STOP_SECONDS):
            return False
        self.tmux.kill_window(window)
        return True

    def _end_all(self, binary: str) -> None:
        """Close every check window, then delete the transcripts of the chats the check started, under every plan's
        folder, and what its status line spooled."""
        self._close_windows(binary)
        try:
            started = self.chats.read_text().split()
        except OSError:
            started = []
        for session in started:
            try:
                if str(uuid.UUID(session)) != session:
                    continue
            except ValueError:
                continue  # only a session ID names a transcript to delete
            for row in self.plans.rows():
                for path in glob.glob(os.path.join(glob.escape(str(row["config"])), "projects", "*",
                                                   session + ".jsonl")):
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        pass  # the plans share one projects folder
        self.chats.unlink(missing_ok=True)
        shutil.rmtree(self.folder / "statusline", ignore_errors=True)

    # Reading

    @staticmethod
    def _transcript(plan: dict, session: str) -> Optional[str]:
        """The chat's transcript, as Claude Code keeps it under the plan's folder."""
        found = sorted(glob.glob(os.path.join(glob.escape(str(plan["config"])), "projects", "*", session + ".jsonl")))
        return found[0] if found else None

    def _active(self, plan: dict, session: str, since: float) -> Optional[str]:
        """The chat's transcript, once it records Remote Control as active since `since`."""
        path = self._transcript(plan, session)
        return path if path and any(said.startswith(REMOTE_ACTIVE) for said in remote_said(path, since)) else None

    def _recorded(self, plan: dict, session: str, since: float) -> str:
        said = remote_said(self._transcript(plan, session), since)
        return f" Claude Code recorded: {said[-1][:200]}" if said else ""

    def _status_usage(self, session: str) -> Optional[dict]:
        """The usage the chat's status line last reported, read as ingest reads a status line, or None before it
        reports any."""
        try:
            lines = (self.folder / "statusline" / "spool" / f"{session}.jsonl").read_text().splitlines()
        except OSError:
            return None
        usage = None
        for raw in lines:
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            data = record.get("data") if isinstance(record, dict) else None
            limits = data.get("rate_limits") if isinstance(data, dict) else None
            if isinstance(limits, dict):
                found = usage_from(limits, float(record["t"]) if number(record.get("t")) else time.time())
                if found["fiveHour"] or found["sevenDay"]:
                    usage = found
        return usage

    def _limit(self) -> str:
        return f"{self.timeout:g} second{'' if self.timeout == 1 else 's'}"

    @staticmethod
    def _until(condition, deadline: float):
        """The condition's value once it holds, or its last value at the deadline (time.monotonic)."""
        while True:
            value = condition()
            if value or time.monotonic() >= deadline:
                return value
            time.sleep(POLL)
