"""A chat another account owns: Claude Code's question about it, and the copy Relay has Claude Code make to answer it.

Claude Code 2.1.339 and later won't carry on a conversation under an account other than the one its transcript says
owns it (its last session-owner record) without asking, in Claude's prompt box's place (Host.screen.ACCOUNT_ASK): Exit
Claude Code, chosen at first and Escape's answer too, Change login, or Copy to <account> and continue, which asks once
more (COPY_ASK) with Go Back chosen and Continue. Continue copies the conversation into a session the signed-in account
owns, and carries on in it; the original stays with the account that started it. Until the question is answered, the
chat takes no prompt and its Remote Control doesn't come on; a copy made in a program with Remote Control gets none in
that program; and Claude's apps show nothing from before the copy. A transcript with no owner record isn't asked about
(2.1.350, the mini, 16 December 2026).

So a chat Relay starts under an account that doesn't own it, as every move does (Sessions._launch), and so the release
check's move step, is copied first (make_copy): a program of its own, with no Remote Control and none of Relay's hooks,
resumes the conversation as a fork with an ID Relay picks (copy_args), Relay answers Copy and then Continue, and stops
the program once the copy is there. The chat then starts on the copy as on any conversation, and isn't asked again.
Now and then Claude Code shows its prompt box first and asks only once a message is sent, which Relay never does: when
the account is known not to own the chat, the program is started again (ATTEMPTS in all). A move is Charles's own
choice to carry his chats to that account, so the copy is his answer, as turning Remote Control on is Relay's standing
one (Sessions._enable). Nothing else is ever pressed: Enter only on those two options, each read off the screen just
before; arrows to reach them; and Escape only on what it closes harmlessly (Host.screen escape_closes), never on the
question, which it would exit. Nothing is copied unless Claude Code asks: a fork a program made without asking is
deleted, and when the account isn't known not to own the chat, it starts on its conversation as it is.

Only the IDs of the plan's account are read, from its folder's .claude.json, never a token: Claude Code keeps those in
the Keychain.
"""
from __future__ import annotations

import glob
import json
import logging
import os
from pathlib import Path
import shutil
import time
from typing import Callable, Iterator, Optional
import uuid

from Host.screen import (ACCOUNT_ASK, ACCOUNT_REACH, COPY_ASK, NOTICE_EVERY, account_question, chosen,
                         escape_closes, prompt_up)
from Host.servers import DEAD

log = logging.getLogger("relay.host")

PREFIX = "copy-"  # the tmux window a copy runs in: copy-<chat>, or the release check's own
# What the copy's program runs with besides the user's settings: no Remote Control, which would start a session in the
# account's apps for a program that's only there to make the copy, and none of Relay's hooks, so ingest never hears of
# it. --settings takes a JSON string as well as a file.
QUIET = json.dumps({"remoteControlAtStartup": False}, separators=(",", ":"))
ASK_GRACE = 3.0       # how long Claude's prompt box shows with no question before the program is taken not to ask
ATTEMPTS = 3          # programs started for a copy that's known to be needed, as one can ask only once sent a message
ARROW_SETTLE = 1.0    # how long a question gets to show an arrow's move before Relay reads it as lost
ENTER_SETTLE = 3.0    # and Enter's answer, so an Enter never lands on the next question unread
MOST_KEYS = 8         # arrows sent in all, past which the question isn't the one Relay knows
STOP_SECONDS = 10.0   # for the copy's program to end on SIGTERM, before SIGKILL
POLL = 0.1


class CopyFailed(Exception):
    """Claude Code didn't make the copy: what didn't happen, in plain English."""


class Stuck(Exception):
    """The copy's program wouldn't stop, nor its window close: Relay's own trouble, not what Claude Code did."""


def window(chat: str) -> str:
    return PREFIX + chat


def copy_args(conversation: str, copy: str) -> list:
    """claude's arguments for the program that makes the copy: the conversation resumed as a fork named `copy`, which
    Claude Code writes once its question is answered (or at once, when it doesn't ask)."""
    return ["--resume", conversation, "--fork-session", "--session-id", copy, "--settings", QUIET]


def _owner(record: object) -> Optional[tuple]:
    """(account, organization) from a session-owner record or an oauthAccount, the organization None when not said."""
    if not isinstance(record, dict) or not isinstance(record.get("accountUuid"), str):
        return None
    org = record.get("organizationUuid")
    return record["accountUuid"], org if isinstance(org, str) else None


def account_of(plan_dir) -> Optional[tuple]:
    """The account signed in in the plan's folder, as Claude Code keeps it in the folder's .claude.json (oauthAccount):
    (account, organization), or None when that can't be read."""
    try:
        with open(Path(plan_dir) / ".claude.json", "rb") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return None
    return _owner(data.get("oauthAccount")) if isinstance(data, dict) else None


def _lines_from_end(path: str, block: int = 1 << 18) -> Iterator[bytes]:
    """The file's lines, last first, read a block at a time from its end."""
    with open(path, "rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        rest = b""
        while end > 0:
            start = max(0, end - block)
            stream.seek(start)
            lines = (stream.read(end - start) + rest).split(b"\n")
            end = start
            rest = lines.pop(0) if start > 0 else b""  # it may begin in the block before
            yield from reversed(lines)


def owner_of(transcript: Optional[str]) -> Optional[tuple]:
    """Who owns the conversation, as its transcript last recorded it (its last session-owner record): (account,
    organization), or None for a transcript with no such record, which Claude Code doesn't ask about, or one that isn't
    there or can't be read. Read from the end, where Claude Code writes the record again as each turn ends."""
    if not transcript:
        return None
    try:
        for line in _lines_from_end(transcript):
            if b'"session-owner"' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("type") == "session-owner":
                found = _owner(record)
                if found is not None:
                    return found
    except OSError:
        return None
    return None


def copy_needed(transcript: Optional[str], plan_dir, moved: bool) -> Optional[bool]:
    """Whether Claude Code will ask before it carries the conversation on in the plan's folder: True when its
    transcript names an owner and the plan's account isn't it (nor its organization, where both say one); False when
    the account owns it, or the transcript names no owner, which Claude Code doesn't ask about; and None, likely but not
    known, when the plan's account can't be read and the chat was `moved` there from another plan."""
    owner = owner_of(transcript)
    if owner is None:
        return False
    account = account_of(plan_dir)
    if account is None:
        return None if moved else False
    return owner[0] != account[0] or (None not in (owner[1], account[1]) and owner[1] != account[1])


def transcript_in(plan_dir, session: str) -> Optional[str]:
    """The conversation's transcript under the plan's folder, in whichever project Claude Code keeps it, or None."""
    found = glob.glob(os.path.join(glob.escape(str(plan_dir)), "projects", "*", session + ".jsonl"))
    return found[0] if found else None


def discard(plan_dir, session: str) -> None:
    """Delete a fork Relay's own program made of a conversation the account owned already: its transcript and the
    folder Claude Code keeps beside it."""
    for path in glob.glob(os.path.join(glob.escape(str(plan_dir)), "projects", "*", session + ".jsonl")):
        Path(path).unlink(missing_ok=True)
        shutil.rmtree(Path(path).with_suffix(""), ignore_errors=True)


def _wants(question: str, option: str) -> bool:
    """Whether the option is the one Relay answers the question with: Copy to <account> and continue, then Continue."""
    if question == ACCOUNT_ASK:
        return option.startswith("Copy to ") and option.endswith(" and continue")
    return option == "Continue"


def _offers_copy(screen: str) -> bool:
    """Whether the question about the account has Copy among the options under its title, which it leaves out for a
    conversation an organization keeps from being copied."""
    lines = [line.strip() for line in screen.splitlines()]
    at = max((i for i, line in enumerate(lines) if ACCOUNT_ASK in line), default=None)
    return at is not None and any(_wants(ACCOUNT_ASK, line.lstrip("\u276f").strip())
                                  for line in lines[at + 1:at + 1 + ACCOUNT_REACH])


def _said(tmux, name: str) -> str:
    """The window's last line, but tmux's note of an ended program, to quote in what didn't happen."""
    lines = [line.strip() for line in tmux.capture(name, join=True).splitlines()
             if line.strip() and not DEAD.match(line.strip())]
    return f" Its screen ended: {lines[-1][:200]}" if lines else ""


def _close(tmux, name: str) -> bool:
    """Stop what runs in the window and close it: True once both have gone, or there was no window."""
    if tmux.window(name) is None:
        return True
    if not tmux.stop(name, timeout=STOP_SECONDS):
        return False
    tmux.kill_window(name)
    return True


def clear(tmux) -> list:
    """Close each copy's window a host that died left, whose program would hold its conversation open: at the host's
    start, with no move under way. The windows that wouldn't close."""
    return [name for name in sorted(tmux.windows()) if name.startswith(PREFIX) and not _close(tmux, name)]


def make_copy(tmux, name: str, command: Callable[[str], list], plan_dir, cwd: Path, limit: float,
              expected: bool) -> Optional[str]:
    """Have Claude Code copy a conversation to the account signed in in the plan's folder: `command(copy)` is claude
    with copy_args for a fork named `copy`, run in the window `name` in `cwd`, whose question about the account is
    answered Copy and then Continue, each reached with the arrows, the way that moves the choice. The copy's ID once
    it's made: Claude Code asked, its prompt box is back, and the copy's transcript is there. When the box shows and
    Claude Code doesn't ask within ASK_GRACE, the fork it made unasked is deleted (discard), and None says the chat goes
    on as it is, unless the copy was `expected`, the account known not to own the chat: then another program starts,
    ATTEMPTS in all. CopyFailed, with what didn't happen, when Claude Code still didn't ask, or nothing came within
    `limit` seconds, the question isn't the one Relay knows, or the program ended. Each program is stopped and its
    window closed before the next starts or this returns: Stuck when they wouldn't."""
    deadline = time.monotonic() + limit
    for attempt in range(1, ATTEMPTS + 1):
        copy = str(uuid.uuid4())
        if not _close(tmux, name):
            raise Stuck(f"what a copy before left running in {name} wouldn't stop")
        tmux.open(name, command(copy), cwd)
        try:
            made = _answer(tmux, name, lambda: transcript_in(plan_dir, copy) is not None, deadline, limit)
        except BaseException:
            _close(tmux, name)
            raise
        if not _close(tmux, name):
            raise Stuck(f"what ran in {name} wouldn't stop")
        if made:
            return copy
        discard(plan_dir, copy)  # a fork Claude Code made without asking: never the copy
        if not expected:
            return None
        log.info("Claude Code showed its prompt box in %s and didn't ask about the account (try %d of %d)", name,
                 attempt, ATTEMPTS)
    raise CopyFailed(f"Claude Code didn't ask about the account in {ATTEMPTS} tries, so it made no copy.")


def _answer(tmux, name: str, copied: Callable[[], bool], deadline: float, limit: float) -> bool:
    arrows = 0
    acted = None        # (the screen a key went to, when, how long it has to change)
    asked = False       # Claude Code asked about the account
    box_since = None    # when Claude's prompt box showed, before it asked
    escaped = None      # when Escape last closed a notice
    towards = {ACCOUNT_ASK: "Down", COPY_ASK: "Up"}  # the way each question's choice moves to Relay's answer
    pressed = None      # (the question, its choice) as an arrow was last sent
    while True:
        now = time.monotonic()
        screen = tmux.capture(name, lines=0)
        question = account_question(screen)
        if acted is not None and screen == acted[0] and now - acted[1] < acted[2]:
            pass  # what the last key did hasn't shown yet: nothing is read off a screen it has changed
        elif question is not None:
            asked, box_since = True, None
            if question == ACCOUNT_ASK and not _offers_copy(screen):
                raise CopyFailed(f"Claude Code asked \"{ACCOUNT_ASK}\" with no Copy to choose." + _said(tmux, name))
            option = chosen(screen, question) or ""
            if pressed == (question, option):  # the arrow didn't move the choice: that end of the list is reached
                towards[question] = "Up" if towards[question] == "Down" else "Down"
            pressed = None
            if _wants(question, option):
                tmux.send_keys(name, "Enter")
                acted = (screen, now, ENTER_SETTLE)
            else:
                arrows += 1
                if arrows > MOST_KEYS:
                    raise CopyFailed(f"Claude Code asked \"{question}\", and Relay couldn't choose "
                                     f"{'Copy' if question == ACCOUNT_ASK else 'Continue'} there." + _said(tmux, name))
                tmux.send_keys(name, towards[question])
                pressed = (question, option)
                acted = (screen, now, ARROW_SETTLE)
        elif prompt_up(screen, footer=None):
            if asked:
                if copied():  # once it's answered, the box is back on the copy
                    return True
            elif box_since is None:
                box_since = now
            elif now - box_since >= ASK_GRACE:
                return False
        elif escape_closes(screen) and (escaped is None or now - escaped >= NOTICE_EVERY):
            tmux.send_keys(name, "Escape")  # a notice that closes itself, or the Claude in Chrome question
            escaped = now
        elif tmux.pane_dead(name):
            raise CopyFailed("Claude Code ended before it made the copy." + _said(tmux, name))
        if now >= deadline:
            done = "make the copy" if asked else "show Claude's prompt box or ask about the account"
            raise CopyFailed(f"Claude Code didn't {done} within {limit:.0f} seconds." + _said(tmux, name))
        time.sleep(POLL)
