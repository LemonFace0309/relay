"""The release test: before Relay uses a new Claude Code, the release on trial must still do everything Relay relies
on, under the current plan, with Haiku, in the check folder (cfg.check_root). The steps, in order:
1. server: a Remote Control server starts there and serves (Host.servers.serving), its "Enable Remote Control?"
   answered as Relay's servers answer it.
2. chat: a chat started with the arguments Relay starts its own with (Host.sessions.chat_args), --remote-control
   and an effort among them, named "Relay release check", shows Claude's prompt box, and its transcript records Remote
   Control as active since it started. Its hooks say what Relay follows a chat by: SessionStart its session, a
   transcript that's there and its folder, as ingest adopts a server's chat by them; UserPromptSubmit the prompt that
   gives it a code word, in bypass; Stop the end of that turn. It replies, and its status line reports usage, and its
   transcript records the turn ending after the reply, stop_hook_summary and turn_duration, by which Relay knows a
   turn finished though its Stop hook never reached it. Then a turn is stopped with Escape, once its reply has begun
   and while the footer says it's under way (an earlier Escape leaves no mark), and Claude Code's stop mark must reach
   the transcript and the footer go back to idle: the footer Relay reads a chat window's turn by. Then its
   program is stopped as Relay stops a chat window's (SIGTERM), and its SessionEnd hook must give the reason "other",
   by which Relay tells a program told to end, as by a restart of the mini, from Charles ending his chat. Last, with a
   `timeout` of its own, a second chat started in Manual, as Claude's apps can start one, with the same settings,
   proves Relay runs every chat as in bypass (Ruling 37): its UserPromptSubmit reports another mode than bypass, its
   Bash tool runs with no permission asked, and Claude's question, AskUserQuestion, still waits for Charles, as
   Relay's hook leaves it out. A question is the cheapest proof of that: Claude asks it in one turn when told to, in
   any mode, where a plan to approve needs plan mode and a plan first, and one matcher leaves both out. Claude not
   calling it when told to says nothing of the release, so the check can be tried again.
3. move, only when another plan has room by the test a move by hand uses (Plans.no_room): once the chat's program has
   ended, the chat resumes under that plan as Relay moves one. When that plan's account doesn't own it, Claude Code
   copies it there first, asked as Relay asks it (Host.accounts), and it resumes from the copy; a release that asks
   something else there, or doesn't make the copy, fails. It resumes with --remote-control and the name its
   transcript keeps, answering the "Enable Remote Control? (y/n)" an account asks before its first Remote Control, as
   Relay's servers answer it. Its transcript records Remote Control as active again, and it still knows the code word,
   with nothing in the check project's memory to learn it from.
4. usage: /usage in an idle claude, typed as the usage probe types it, reads every window the chat's status line
   reported or /usage shows, each with its reset time.

Each step has `timeout` seconds, its waits and settles included. Nothing is typed into a window before Claude's prompt
box is up there. The first chat and the idle claude never answer the Enable question: their account was enabled the
step before, so a release that asks again fails there. run always returns a result. It names the first step that
failed, with what didn't happen. When Relay couldn't run the check itself, it names no step: tmux, the disk, Relay's
database or a read failed, a window wouldn't stop, or the plan is gone, which it says in plain English (couldnt). That
says nothing of the release, so the check can be tried again. Only a file that isn't there yet reads as nothing
written; any other read error is Relay's.

The check's programs run with Relay's Remote Control settings, their hooks and status line spooling in a folder of the
check's own beside the one its chats run in (check-hooks): ingest never reads there, so Relay never adopts its chats,
and what the hooks report, the code word among it, is nowhere under the folder a chat could search for it. Each runs in
a window named check-*,
stopped and closed, its programs gone, as soon as its step is over, and in any case before run returns. The chat's
transcript is then deleted, its copy's too, with the folders Claude Code keeps beside them and the check project's
memory, so no "Relay release check" chat stays in the resume lists and the code word stays in no memory. One check
runs at a time, and each starts by ending whatever a check that died left; clear() does only that, for the daemon's
start, and never raises. It takes neither Servers.lock nor the exclusive lock: it runs on a thread of its own while the
daemon goes on.
"""
from __future__ import annotations

import glob
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import time
from typing import NamedTuple, Optional
import uuid

from Contracts.tmux_session import TmuxError
from Host import HostError, accounts, processes
from Host.config import HostConfig
from Host.ingest import normalize, number, strip_wrapper, usage_from
from Host.locks import file_lock
from Host.overlay import rc_settings, write_hook
from Host.plans import Plans, claude_command
from Host.screen import (BYPASS_FOOTER, ENABLE_ASK, NOTICE_EVERY, PERMISSION_ASK, REMOTE_ACTIVE, asking, escape_closes,
                         closing_notice, prompt_up, turn_under_way)
from Host.servers import DEAD, STOP_GRACE, family_of, server_args, serving, wait_out
from Host.sessions import REMOTE_PERMISSION, chat_args
from Host.store import atomic_json
from Host.tmux import HostTmux
from Host.transcripts import (FINISHED, remote_said, reply_blocks, tool_results, turn_ends, turn_stopped,
                              waits_for_charles)
from Host.usage_probe import UsageProbe, reader_args

log = logging.getLogger("relay.host")

# What Relay's own parts raise when they fail: tmux, the disk and other OS calls, the mini's process listing, its
# database, and a window that won't stop. None of it is the release's doing.
RELAYS_OWN = (HostError, TmuxError, OSError, subprocess.SubprocessError, processes.Unlisted, sqlite3.Error)

# passed, or the step that failed (None when Relay couldn't run the check itself), and what didn't happen.
CheckResult = NamedTuple("CheckResult", [("passed", bool), ("step", Optional[str]), ("detail", str)])

STEPS = ("server", "chat", "move", "usage")
NAME = "Relay release check"  # the check's chats, and any its server starts, as Claude's apps list them
MODEL = "haiku"
MANUAL = "manual"  # the mode the check's first chat runs in, which asks before every tool unless Relay's hook answers
EFFORT = "low"  # Relay starts each chat again with the effort it last ran at (chat_args): so does the check its own
PREFIX = "check-"
SERVER, CHAT, MOVED, IDLE = "check-server", "check-chat", "check-move", "check-usage"
COPY = "check-copy"  # the window the moved chat is copied to the other plan's account in (Host.accounts)
IN_MANUAL = "check-manual"  # the window of the chat started in Manual
SETTLE = 1.0        # once Claude's prompt box shows or comes back, for its input to be ready (contract C1)
POLL = 0.1
STOP_SECONDS = 10.0  # for a chat's program to end on SIGTERM, before SIGKILL
# The word belongs to this conversation alone: a word to remember for later could go to Claude's memory, which a
# resumed chat could read it from even without its transcript.
REMEMBER = "This conversation's code word is {word}. Reply with just OK."
# A turn that runs long once its reply has begun: a tool call that takes twenty seconds. Claude Code refuses a
# foreground `sleep`, so it's a ping.
STOP = "Run `ping -c 20 127.0.0.1` in the shell and wait for it to finish, then reply with just: done."
RECALL = "What is this conversation's code word? Reply with just the word."
# The chat started in Manual: a shell command that prints a word and ends, and then a question for Charles.
SAID = "relay-manual-check"
RUN = f"Run `echo {SAID}` in the shell, then reply with just: done."
ASK = 'Use the AskUserQuestion tool now to ask me "Go on?", with the options Yes and No, and wait for my answer.'
WINDOWS = {"fiveHour": "the session window", "sevenDay": "the weekly window"}


def unread(reported: dict, read: Optional[dict]) -> list:
    """The usage windows the status line reported or /usage showed that /usage didn't read with a reset time."""
    read = read or {}
    return [name for name in WINDOWS
            if (reported.get(name) or read.get(name)) and not (read.get(name) or {}).get("resetsAt")]


def _texts(blocks: list) -> list:
    return [str(b.get("text")) for b in blocks if b.get("type") == "text" and str(b.get("text") or "").strip()]


class _Unstoppable(Exception):
    """A check window whose programs wouldn't end."""


class _NotAsked(Exception):
    """Claude didn't call AskUserQuestion when the check asked it to, which says nothing of the release."""


# Why Relay couldn't run the check, in plain English for the panel, for each fault of Relay's own (RELAYS_OWN) but a
# HostError, which says it itself. The error as it was goes to the log.
FAULTS = ((TmuxError, "its tmux server didn't answer"),
          (processes.Unlisted, "it couldn't list the mini's programs"),
          (sqlite3.Error, "its database was busy or couldn't be read"),
          (subprocess.SubprocessError, "a program it ran didn't finish"),
          (_Unstoppable, "a program it started wouldn't stop"),
          (_NotAsked, "Claude didn't call AskUserQuestion when the check asked it to"),
          (OSError, "it couldn't read or write a file of its own"))


def couldnt(error: BaseException) -> str:
    """The detail of a check Relay couldn't run, in plain English: a HostError's own words, or a sentence for the
    kind of fault, or, for one Relay didn't foresee, where to look."""
    if isinstance(error, HostError):
        return f"Relay couldn't run the check: {error}"
    why = next((why for kind, why in FAULTS if isinstance(error, kind)), None)
    if why is None:
        return "Relay couldn't run the check. Relay Host's log says why."
    return f"Relay couldn't run the check, as {why}."


class _Run:
    """One check's own: the release on trial, the plans, the chat it starts and what the chat's status line said."""

    def __init__(self, binary: str, plan: dict, other: Optional[dict]):
        self.binary = binary
        self.plan = plan
        self.other = other
        self.chat = str(uuid.uuid4())
        self.manual = str(uuid.uuid4())  # the chat started in Manual
        self.word = secrets.token_hex(4)
        self.reported: Optional[dict] = None


class ReleaseCheck:
    def __init__(self, cfg: HostConfig, tmux: HostTmux, plans: Plans, timeout: float = 60.0):
        self.cfg = cfg
        self.tmux = tmux
        self.plans = plans
        self.timeout = float(timeout)  # for each step
        self.settle = SETTLE
        self.folder = cfg.check_root / "release-check"  # its settings, its lock
        self.settings = self.folder / "settings.json"
        # Where its chats' hooks and status lines spool, as Relay's do in its host: outside check_root, where its chats
        # run, as UserPromptSubmit's payload holds the code word.
        self.records = cfg.host / "check-hooks"
        self.chats = self.folder / "chats"  # the session ID of each chat it starts, so its transcript can go

    def run(self, binary: str, plan_id: str) -> CheckResult:
        """Try the release at `binary` under the plan, step by step. It passes only if every step does; otherwise
        the first that failed is named, with what didn't happen. When Relay couldn't run the check itself, no step
        is named, and the check can be tried again."""
        try:
            plan = self.plans.require(plan_id)
            other = self._other_plan(plan_id)
            self.folder.mkdir(parents=True, exist_ok=True)
            with self._alone():
                try:
                    self._end_all(binary)  # what a check that died left
                    write_hook(self.cfg)  # the copy of hook.py its settings name, as Relay's own do
                    atomic_json(self.settings, self._settings())
                    run = _Run(binary, plan, other)
                    for step in STEPS:
                        if step == "move" and other is None:
                            continue
                        failed = self._step(step, run)
                        if failed:
                            log.info("release check of %s failed at %s: %s", binary, step, failed)
                            return CheckResult(False, step, failed)
                finally:
                    self._end_all(binary)
        except RELAYS_OWN + (_Unstoppable, _NotAsked) as error:
            log.info("release check of %s couldn't run: %s: %s", binary, type(error).__name__, error)
            return CheckResult(False, None, couldnt(error))
        except Exception as error:  # a fault of Relay's own, whatever it is: the caller always gets a result
            log.exception("release check of %s couldn't run", binary)
            return CheckResult(False, None, couldnt(error))
        log.info("release check of %s passed", binary)
        if other is None:
            return CheckResult(True, None, "The server, chat and usage steps passed. The move wasn't tried: no "
                                           "other plan is signed in with room.")
        return CheckResult(True, None, "The server, chat, move and usage steps passed.")

    def clear(self) -> bool:
        """End whatever a check cut short left, as each check does before it starts: its windows and their programs,
        its chat's transcript and the check project's memory. For the daemon's start, after a restart cut a check
        short. A leftover server's chats aren't known by its binary here, so only the server itself is waited for.
        True once all of it has gone. False, with nothing touched, while a check runs, as what's there is its own, or
        when something couldn't be ended, which is logged and tried again by the next check or clear(). It never
        raises. It returns at once when nothing was left, and can take up to about three minutes when every leftover
        program ignores being told to stop (STOP_GRACE and the ends after it, for a server, and SIGTERM, then SIGKILL,
        for each other window), so call it off the daemon's loop."""
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with self._alone(blocking=False) as alone:
                return alone and self._end_all(None)
        except Exception as error:  # whatever it is: the daemon's start goes on
            log.warning("release check: couldn't clear what a check left: %s", error)
            return False

    def _settings(self) -> dict:
        """The settings Relay's Remote Control chats get (rc_settings), their hooks and status line spooling in the
        check's own folder for them (records), where ingest never reads, so Relay never adopts the check's chats."""
        # What a Mac in bypass relies on, whatever this one's setting: a release that breaks it fails for everyone.
        return rc_settings(self.cfg, root=self.records, mode="bypass")

    def _other_plan(self, plan_id: str) -> Optional[dict]:
        """The first other plan a move by hand would take (Plans.no_room), or None."""
        return next((row for row in self.plans.rows()
                     if row["id"] != plan_id and self.plans.no_room(row) is None), None)

    def _alone(self, blocking: bool = True):
        """One check at a time, across threads and processes: a lock on a file of the check's own. Without blocking,
        it yields False while a check holds it."""
        return file_lock(self.folder / "lock", blocking)

    def _step(self, step: str, run: _Run) -> Optional[str]:
        """What didn't happen in the step, or None when it passed. Its windows close either way: one that won't means
        Relay couldn't run the check (_Unstoppable)."""
        deadline = time.monotonic() + self.timeout
        try:
            failed = getattr(self, "_" + step)(run, deadline)
        finally:
            stuck = self._close_windows(run.binary)
        if stuck and not failed:
            raise _Unstoppable(f"what ran in {', '.join(stuck)} wouldn't stop")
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
            if ENABLE_ASK in screen and not answered:  # as Relay's servers answer it, the first time for a plan
                answered = True
                self.tmux.answer_yes(SERVER)
            if time.monotonic() >= deadline:
                return f"The server didn't connect within {self._limit()}."
            time.sleep(POLL)

    def _chat(self, run: _Run, deadline: float) -> Optional[str]:
        with open(self.chats, "a") as record:  # first, so a check that dies still knows to delete its transcript
            record.write(run.chat + "\n")
        args = chat_args(run.chat, self.settings, effort=EFFORT, new=True, name=NAME, model=MODEL)
        launched = self._open(run, CHAT, run.plan, args)
        failed = self._ready(CHAT, deadline, "The chat")
        if failed:
            return failed
        path = self._until(lambda: self._active(run.plan, run.chat, launched), deadline)
        if not path:
            return (f"The chat didn't record Remote Control as active within {self._limit()}."
                    + self._recorded(run.plan, run.chat, launched))
        failed = self._started(run, deadline)
        if failed:
            return failed
        remember = REMEMBER.format(word=run.word)
        if not self._type(CHAT, remember, deadline):
            return f"Claude's prompt box wasn't up for the chat's first prompt within {self._limit()}."
        if not self._until(lambda: _texts(reply_blocks(path, remember, strict=True)), deadline):
            return f"The chat didn't reply within {self._limit()}."
        failed = self._asked(remember, deadline)
        if failed:
            return failed
        run.reported = self._until(lambda: self._status_usage(run.chat), deadline)
        if not run.reported:
            return f"The chat's status line didn't report usage within {self._limit()}."
        if not self._until(lambda: self._idle(CHAT), deadline):
            return f"Claude's footer still said the chat's first turn was under way after {self._limit()}."
        if not self._until(lambda: self._hooked("Stop"), deadline):
            return f"The chat ran no Stop hook for its first turn within {self._limit()}."
        # Both of what Claude Code records as a turn ends (FINISHED), which Relay reads a finished turn by.
        if not self._until(lambda: set(FINISHED) <= set(turn_ends(path, remember, strict=True)), deadline):
            missing = [kind for kind in FINISHED if kind not in turn_ends(path, remember, strict=True)]
            return (f"The chat's transcript didn't record its first turn ending within {self._limit()}: no "
                    f"{' or '.join(missing)} after its reply.")
        self._settle(deadline)  # as Relay's own delivery waits once a session is idle again
        if not self._type(CHAT, STOP, deadline):
            return f"Claude's prompt box wasn't up for the chat's second prompt within {self._limit()}."
        if not self._until(lambda: reply_blocks(path, STOP, strict=True), deadline):
            return f"The chat didn't start replying to its second prompt within {self._limit()}."
        if not self._until(lambda: turn_under_way(self.tmux.capture(CHAT, lines=0)), deadline):
            return "Claude's footer didn't say the chat's second turn was under way, so it wasn't stopped."
        self.tmux.send_keys(CHAT, "Escape")
        if not self._until(lambda: turn_stopped(path, strict=True), deadline):
            return f"Escape didn't leave Claude Code's stop mark in the transcript within {self._limit()}."
        if not self._until(lambda: self._idle(CHAT), deadline):
            return f"Claude's footer still said the stopped turn was under way after {self._limit()}."
        return self._ended(run, deadline) or self._in_manual(run, time.monotonic() + self.timeout)

    def _in_manual(self, run: _Run, deadline: float) -> Optional[str]:
        """What a chat started in Manual didn't show of Relay running every chat as in bypass (Ruling 37), or None:
        its UserPromptSubmit reports another mode than bypass, so the proof is Relay's hook's; its Bash tool runs with
        no permission asked, Relay's PreToolUse hook answering it; and Claude's question still waits for Charles, as
        the hook leaves it out. Claude not asking when told to says nothing of the release (_NotAsked)."""
        with open(self.chats, "a") as record:  # first, so a check that dies still knows to delete its transcript
            record.write(run.manual + "\n")
        args = chat_args(run.manual, self.settings, effort=EFFORT, new=True, name=NAME, model=MODEL, mode=MANUAL)
        self._open(run, IN_MANUAL, run.plan, args)
        who = "The chat started in Manual"
        failed = self._ready(IN_MANUAL, deadline, who, footer=None)  # Manual's footer has no mode sign
        if failed:
            return failed
        path = self._until(lambda: self._transcript(run.plan, run.manual), deadline)
        if not path or not self._type(IN_MANUAL, RUN, deadline, footer=None):
            return f"Claude's prompt box wasn't up for its prompt in the chat started in Manual within {self._limit()}."
        modes = self._until(lambda: [data.get("permission_mode") for data in self._hooked("UserPromptSubmit")
                                     if data.get("session_id") == run.manual], deadline)
        if not modes:
            return f"{who} ran no UserPromptSubmit hook within {self._limit()}."
        if modes[0] == REMOTE_PERMISSION:
            return (f"{who} ran in {REMOTE_PERMISSION}, so the check couldn't prove Relay's settings answer its tool "
                    "calls.")

        def tool() -> Optional[str]:
            """"asked" once Claude Code asks before the tool runs, and "ran" once its result holds what it printed."""
            if PERMISSION_ASK in self.tmux.capture(IN_MANUAL, lines=0):
                return "asked"
            return "ran" if any(SAID in result for result in tool_results(path, RUN, strict=True)) else None
        how = self._until(tool, deadline)
        if how == "asked":
            return ("Claude Code asked before the Bash tool ran in the chat started in Manual, though Relay's settings "
                    "answer every tool call: a chat Claude's apps start in Manual or Auto would ask you before "
                    "each tool.")
        if how != "ran":
            return f"{who} didn't run its Bash tool within {self._limit()}." + self._said(IN_MANUAL)
        if not self._until(lambda: set(FINISHED) <= set(turn_ends(path, RUN, strict=True)), deadline):
            return f"{who} didn't finish its turn within {self._limit()}."
        self._settle(deadline)
        if not self._type(IN_MANUAL, ASK, deadline, footer=None):
            return (f"Claude's prompt box wasn't up for its question in the chat started in Manual within "
                    f"{self._limit()}.")
        called = lambda: any(b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion"
                             for b in reply_blocks(path, ASK, strict=True))
        if not self._until(lambda: called() or turn_ends(path, ASK, strict=True), deadline) or not called():
            raise _NotAsked(f"{who} didn't call AskUserQuestion")
        self._settle(deadline)  # a moment for an answer to come, which none should
        if not waits_for_charles(path, strict=True):
            return ("Relay's settings answered Claude's question for you in the chat started in Manual: a question "
                    "or a plan to approve would go on without you.")
        return None

    def _started(self, run: _Run, deadline: float) -> Optional[str]:
        """What the chat's SessionStart hook didn't say of what ingest adopts a server's chat by, or None: its session,
        a transcript that's there, and the folder it runs in."""
        started = self._until(lambda: self._hooked("SessionStart"), deadline)
        if not started:
            return f"The chat ran no SessionStart hook within {self._limit()}."
        data = started[0]
        if data.get("session_id") != run.chat:
            return "The chat's SessionStart hook didn't name its session."
        transcript = data.get("transcript_path")
        if not isinstance(transcript, str) or not os.path.isfile(transcript):
            return "The chat's SessionStart hook didn't name a transcript that's there."
        cwd = data.get("cwd")
        if not isinstance(cwd, str) or Path(cwd).resolve() != self.cfg.check_root.resolve():
            return "The chat's SessionStart hook didn't name the folder it runs in."
        return None

    def _asked(self, prompt: str, deadline: float) -> Optional[str]:
        """What the chat's UserPromptSubmit hook didn't say of its first prompt, or None: the prompt, and that it ran in
        bypass, as Relay starts its chats."""
        asked = self._until(lambda: [data for data in self._hooked("UserPromptSubmit")
                                     if normalize(strip_wrapper(str(data.get("prompt") or ""))) == normalize(prompt)],
                            deadline)
        if not asked:
            return f"The chat's UserPromptSubmit hook didn't report its first prompt within {self._limit()}."
        mode = asked[0].get("permission_mode")
        if mode != REMOTE_PERMISSION:
            return f"The chat's UserPromptSubmit hook said its permission mode was {mode}, not {REMOTE_PERMISSION}."
        return None

    def _ended(self, run: _Run, deadline: float) -> Optional[str]:
        """Stop the chat's program as Relay stops a chat window's (SIGTERM to its window's programs, Tmux.stop), and
        what its SessionEnd hook didn't say, or None: the reason "other", by which Relay tells a program told to end,
        as by a restart of the mini, from Charles ending his chat."""
        if not self._close(CHAT, run.binary):
            raise _Unstoppable(f"what ran in {CHAT} wouldn't stop")
        ended = self._until(lambda: self._hooked("SessionEnd"), deadline)
        if not ended:
            return f"Relay stopped the chat, and it ran no SessionEnd hook within {self._limit()}."
        reason = ended[0].get("reason")
        if reason != "other":
            return f"Relay stopped the chat, and its SessionEnd hook gave the reason {reason}, not other."
        return None

    def _move(self, run: _Run, deadline: float) -> Optional[str]:
        """The chat comes back under the other plan, from a copy Claude Code makes there first when that plan's account
        doesn't own it, as Relay moves one (Sessions._launch). Its program ended with the step before, as each step's
        windows close, so the conversation never has two."""
        where = run.other.get("label") or run.other["id"]
        self._forget_memory(run.plan, run.chat)  # what it may have kept of the word in the chat step
        failed, chat = self._copy(run, where, deadline)
        if failed:
            return failed
        launched = self._open(run, MOVED, run.other, chat_args(chat, self.settings, effort=EFFORT, model=MODEL))
        failed = self._ready(MOVED, deadline, f"The chat resumed under {where}", enable=True)
        if failed:
            return failed
        path = self._until(lambda: self._active(run.other, chat, launched), deadline)
        if not path:
            return (f"The chat resumed under {where} didn't record Remote Control as active within "
                    f"{self._limit()}." + self._recorded(run.other, chat, launched))
        if not self._type(MOVED, RECALL, deadline):
            return f"Claude's prompt box wasn't up for the resumed chat's prompt within {self._limit()}."

        def answered() -> list:
            """Its reply, once it names the word or its turn is over."""
            texts = _texts(reply_blocks(path, RECALL, strict=True))
            done = any(run.word in text.lower() for text in texts) or (texts and self._idle(MOVED))
            return texts if done else []
        texts = self._until(answered, deadline)
        if not texts:
            return f"The chat resumed under {where} didn't reply within {self._limit()}."
        if not any(run.word in text.lower() for text in texts):
            return (f"The chat resumed under {where} didn't remember this conversation's code word. It said: "
                    f"{texts[-1][:200]}")
        return None

    def _copy(self, run: _Run, where: str, deadline: float) -> tuple:
        """What didn't happen as Claude Code copied the chat to the other plan's account, which doesn't own it, or None,
        and the conversation the move resumes: the copy, or the chat itself when the account owns it already, or
        Claude Code didn't ask (Host.accounts)."""
        plan_dir = Path(run.other["config"])
        needed = accounts.copy_needed(self._transcript(run.plan, run.chat), plan_dir, moved=True)
        if needed is False:
            return None, run.chat
        self.plans.trust(plan_dir, self.cfg.check_root)

        def command(copy: str) -> list:
            with open(self.chats, "a") as record:  # first, so a check that dies still knows to delete its transcript
                record.write(copy + "\n")
            return claude_command(self.cfg, plan_dir, accounts.copy_args(run.chat, copy), binary=run.binary)
        try:
            copy = accounts.make_copy(self.tmux, COPY, command, plan_dir, self.cfg.check_root,
                                      max(0.0, deadline - time.monotonic()), expected=needed is True)
        except accounts.CopyFailed as error:
            return f"Claude Code didn't copy the chat to {where}'s account: {error}", None
        except accounts.Stuck as error:
            raise _Unstoppable(str(error)) from error
        return None, copy or run.chat

    def _usage(self, run: _Run, deadline: float) -> Optional[str]:
        self._open(run, IDLE, run.plan, reader_args(str(uuid.uuid4())))  # as the usage probe starts its claude
        failed = self._ready(IDLE, deadline, "The idle claude", footer=None)
        if failed:
            return failed
        probe = UsageProbe(self.plans.db, self.cfg, self.tmux, self.plans)
        probe.panel_wait = max(0.0, deadline - time.monotonic())
        usage = probe.ask(IDLE, time.time())
        if usage is None:
            return f"/usage didn't show fresh numbers for the plan within {self._limit()}."
        missing = unread(run.reported, usage)
        if missing:
            return f"/usage didn't show {' or '.join(WINDOWS[name] for name in missing)} with a reset time."
        return None

    # Windows

    def _open(self, run: _Run, window: str, plan: dict, args: list) -> float:
        """Start the release on trial in the window, under the plan, in the check folder. When it started."""
        plan_dir = Path(plan["config"])
        self.plans.trust(plan_dir, self.cfg.check_root)
        started = time.time()
        self.tmux.open(window, claude_command(self.cfg, plan_dir, args, binary=run.binary), self.cfg.check_root)
        return started

    def _ready(self, window: str, deadline: float, who: str, footer: Optional[tuple] = BYPASS_FOOTER,
               enable: bool = False) -> Optional[str]:
        """None once Claude's prompt box is up in the window, in bypass unless `footer` says otherwise, and its input
        has had a moment; else what didn't happen, said of `who`. With `enable`, the "Enable Remote Control? (y/n)"
        an account asks before its first Remote Control is answered once, as Relay's servers answer it: only while
        it waits on the bottom line with no box up, so y is never typed into a prompt."""
        answered = False
        closer = self._closer(window)

        def up() -> bool:
            nonlocal answered
            screen = self.tmux.capture(window, lines=0)
            if prompt_up(screen, footer):
                return True
            closer(screen)
            if enable and not answered and asking(screen) == ENABLE_ASK:
                answered = True
                self.tmux.answer_yes(window)
            return self.tmux.pane_dead(window)
        self._until(up, deadline)
        if prompt_up(self.tmux.capture(window, lines=0), footer):
            self._settle(deadline)
            return None
        if self.tmux.pane_dead(window):
            return f"{who} stopped before it showed Claude's prompt box." + self._said(window)
        return f"{who} didn't show Claude's prompt box within {self._limit()}." + self._said(window)

    def _closer(self, window: str):
        """A function of the window's screen that presses Escape on what stands in the prompt box's place and Escape
        answers (Host.screen escape_closes): a notice Claude Code closes itself, which 2.1.334 starts with for about a
        minute, or "Claude in Chrome extension detected", which a new account is asked as a claude starts. Again every
        NOTICE_EVERY seconds while it shows, as a dialog not yet taking keys loses a press. Escape closes the notice as
        its timeout does and keeps browser tools off, as they were, and changes no other setting; Enter would pick an
        option, so only Escape is ever sent, and only while no box is up. Logged at the first press, and once more if
        it took another."""
        last = [None]
        pressed = [0]

        def close(screen: str) -> None:
            now = time.monotonic()
            if not escape_closes(screen) or (last[0] is not None and now - last[0] < NOTICE_EVERY):
                return
            last[0] = now
            pressed[0] += 1
            if pressed[0] == 1:
                log.info("release check: %s shows %s, and Escape closed it", window, "a notice Claude Code closes "
                         "itself" if closing_notice(screen) else "the Claude in Chrome question")
            elif pressed[0] == 2:
                log.info("release check: %s still showed it, and Escape closed it again", window)
            self.tmux.send_keys(window, "Escape")
        return close

    def _settle(self, deadline: float) -> None:
        """A moment for Claude's input to be ready (SETTLE), within the step's limit."""
        time.sleep(min(self.settle, max(0.0, deadline - time.monotonic())))

    def _type(self, window: str, text: str, deadline: float, footer: Optional[tuple] = BYPASS_FOOTER) -> bool:
        """Paste the prompt and press Enter, as Relay delivers one, once Claude's prompt box is up, in bypass unless
        `footer` says otherwise."""
        closer = self._closer(window)

        def up() -> bool:
            screen = self.tmux.capture(window, lines=0)
            if prompt_up(screen, footer):
                return True
            closer(screen)
            return False
        if not self._until(up, deadline):
            return False
        self.tmux.paste(window, text)
        self.tmux.enter(window)
        return True

    def _idle(self, window: str, footer: Optional[tuple] = BYPASS_FOOTER) -> bool:
        screen = self.tmux.capture(window, lines=0)
        return prompt_up(screen, footer) and not turn_under_way(screen)

    def _said(self, window: str) -> str:
        """The window's last line, other than tmux's note of an ended program, to quote in a detail. Read with the
        lines above the screen: tmux scrolls an ended program's last words up there to write its note."""
        lines = [line.strip() for line in self.tmux.capture(window, join=True).splitlines()
                 if line.strip() and not DEAD.match(line.strip())]
        return f" Its screen ended: {lines[-1][:200]}" if lines else ""

    def _close_windows(self, binary: Optional[str]) -> list:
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

    def _close(self, window: str, binary: Optional[str]) -> bool:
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

    def _end_all(self, binary: Optional[str]) -> bool:
        """Close every check window, then delete the transcripts of the chats the check started, under every plan's
        folder, what Claude's memory may hold of the code word in the check's project, and what the status line
        spooled. True once all of it has gone. It never raises: what it couldn't do is logged, as it says nothing of
        the release, and the next check or clear() tries again."""
        done = True
        try:
            stuck = self._close_windows(binary)
            if stuck:
                log.warning("release check: what ran in %s wouldn't stop", ", ".join(stuck))
                done = False
            self._delete_chats()  # once their programs are gone
        except RELAYS_OWN as error:
            log.warning("release check: couldn't end what its chats left: %s", error)
            done = False
        shutil.rmtree(self.records, ignore_errors=True)
        return done

    def _delete_chats(self) -> None:
        """Delete the transcripts of the chats the check started, under every plan's folder, and the check project's
        memory with them. The record of them goes last, so a delete that fails is tried again."""
        try:
            started = self.chats.read_text().split()
        except FileNotFoundError:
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
                    shutil.rmtree(Path(path).with_suffix(""), ignore_errors=True)  # what Claude Code keeps beside it
                    shutil.rmtree(Path(path).parent / "memory", ignore_errors=True)  # the check project's
        self.chats.unlink(missing_ok=True)

    def _forget_memory(self, plan: dict, session: str) -> None:
        """Remove what Claude's memory keeps in the project of the chat's transcript: the check's own project."""
        path = self._transcript(plan, session)
        if path:
            shutil.rmtree(Path(path).parent / "memory", ignore_errors=True)

    # Reading

    @staticmethod
    def _transcript(plan: dict, session: str) -> Optional[str]:
        """The chat's transcript, as Claude Code keeps it under the plan's folder, or None while there's none. A folder
        that can't be read raises: that isn't Claude Code writing nothing."""
        try:
            projects = sorted(entry.path for entry in os.scandir(Path(plan["config"]) / "projects") if entry.is_dir())
        except FileNotFoundError:
            return None
        for project in projects:
            path = os.path.join(project, session + ".jsonl")
            try:
                os.stat(path)
            except FileNotFoundError:
                continue
            return path
        return None

    def _active(self, plan: dict, session: str, since: float) -> Optional[str]:
        """The chat's transcript, once it records Remote Control as active since `since`."""
        path = self._transcript(plan, session)
        return path if path and any(said.startswith(REMOTE_ACTIVE)
                                    for said in remote_said(path, since, strict=True)) else None

    def _recorded(self, plan: dict, session: str, since: float) -> str:
        said = remote_said(self._transcript(plan, session), since, strict=True)
        return f" Claude Code recorded: {said[-1][:200]}" if said else ""

    def _spooled(self) -> list:
        """What the check's chats' hooks and status lines spooled in its folder for them (records), as hook.py
        appends it, oldest first in each chat's file. A file that went is nothing yet; any other read error is Relay's.
        Lines end at a newline alone: hook.py writes a U+2028 in a prompt as it is."""
        found = []
        for path in sorted((self.records / "spool").glob("*.jsonl")):
            try:
                lines = path.read_text().split("\n")
            except FileNotFoundError:
                continue
            for raw in lines:
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(record, dict) and isinstance(record.get("data"), dict):
                    found.append(record)
        return found

    def _hooked(self, event: str) -> list:
        """What the chats' hooks reported for the event, as Claude Code passed it, oldest first."""
        return [record["data"] for record in self._spooled() if record.get("event") == event]

    def _status_usage(self, session: str) -> Optional[dict]:
        """The usage the chat's status line last reported, read as ingest reads a status line, or None before it
        reports any."""
        usage = None
        for record in self._spooled():
            limits = record["data"].get("rate_limits")
            if record.get("event") == "statusline" and record["data"].get("session_id") == session and \
                    isinstance(limits, dict):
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
