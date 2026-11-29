"""python3 -m Host watch: what Relay is doing on this Mac, on one live screen in the terminal.

The screen, top to bottom: a header naming the active account, the Claude Code Relay runs and the folders serving,
with any problem in the panel's words; the chats that are live or were active in the last hour, newest activity first;
the folders; the last lines of host.log; and the keys. It reads everything afresh every REFRESH seconds.

It reads Relay Host's records and changes nothing: host.db opened read-only, host.log, and Relay's tmux windows as
list-windows gives them. It takes no lock of Relay's, and starts, stops or types into nothing of Relay's. Whether
Relay Host answers is its API's answer to a request with no token, which reads nothing.

Enter watches a chat or a folder's server live, read-only (Watching), and q or Esc comes back to the list.
"""
from __future__ import annotations

from contextlib import contextmanager
import curses
import http.client
import json
import locale
import logging
import math
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import threading
import time
from typing import Callable, Iterator, NamedTuple, Optional
import unicodedata
from urllib.parse import quote

from Host import transcripts
from Host.config import HostConfig
from Host.db import LIVE_STATES, HostDB, folder_name
from Host.folders import Folders, folder_of, server_window
from Host.ingest import number
from Host.plans import Plans, plural
from Host.sessions import background_since
from Host.tmux import HEIGHT, WIDTH, HostTmux
from Host.transcripts import background_running, background_said, record, waits_for_charles
from Host.transfer import Transfer
from Host.updater import Updater

REFRESH = 2.0           # how often the screen reads everything afresh
HOUR = 3600.0           # a chat that rested shows this long after it did
LOG_LINES = 8           # the lines of host.log the screen shows
NEVER_RAN = "Relay Host hasn't run on this Mac yet"
DOT = "●"          # each row's mark
ELLIPSIS = "…"
IN_APPS = "in claude.ai"  # a chat its folder's server runs, with no screen of its own
# A chat's state as Relay Host records it, in plain words: a turn under way is working, and a turn that failed, failed.
WORDS = {"running": "working", "needs_you": "needs you", "error": "failed"}
# The tone of each state's mark: working and serving green, waiting on Charles amber, failed red, starting cyan.
TONES = {"working": "green", "needs you": "amber", "starting": "cyan", "failed": "red", "parked": "dim",
         "stopped": "dim", "serving": "green", "blocked": "amber", "error": "red"}


def ago(seconds: float) -> str:
    """How long ago, in its largest whole unit: 12s, 4m, 3h, 2d."""
    seconds = max(0.0, seconds)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return f"{int(seconds)}s"


def cut(text: str, room: int) -> str:
    """The text in `room` characters at most, cut short with an ellipsis that shows it was."""
    if room <= 0:
        return ""
    return text if len(text) <= room else text[:room - 1].rstrip() + ELLIPSIS


# Chats

class Chat(NamedTuple):
    id: str
    title: Optional[str]
    folder: str           # the project it's in, as Claude's sidebar groups it
    state: str            # in plain words (chat_state)
    active: float         # when it was last active (active_at)
    live: bool            # a program runs for it
    in_apps: bool         # its folder's server runs it, with no screen of its own
    server: Optional[str]  # the served folder whose server runs it
    window: Optional[str]  # the window that shows it: its own, or its folder's server's for one in claude.ai
    agents: int = 0       # the subagents its program runs in the background (Work)
    shells: int = 0       # and the shells


class Work(NamedTuple):
    """The background work a live chat's program runs, as Relay counts it when a restart waits for it (Background)."""
    agents: int = 0                  # subagents
    shells: int = 0                  # background shells
    written: Optional[float] = None  # when the running subagents' transcripts were last written


def work_words(agents: int, shells: int, short: bool = False) -> str:
    """The background work a chat's program runs, in words: "9 subagents working", "2 background shells", "9
    subagents, 1 shell working"; `short`, as a narrow row has room for: "9 subagents", "2 shells", "9 subagents, 1
    shell". Empty when it runs none."""
    if not agents:
        return (plural(shells, "shell") if short else plural(shells, "background shell")) if shells else ""
    words = plural(agents, "subagent") + (f", {plural(shells, 'shell')}" if shells else "")
    return words if short else words + " working"


def chat_state(row: dict, waits: bool = False) -> str:
    """The chat's state in plain words: working while a turn runs, or needs you while Claude's question or plan to
    approve waits for Charles (`waits`), and idle, starting, failed, parked or stopped."""
    state = row.get("state")
    if state == "running" and waits:
        return "needs you"
    return WORDS.get(state, (state or "unknown").replace("_", " "))


def shown(row: dict, now: float) -> bool:
    """Whether the list shows the chat: while it's live, and for an hour after it rested, parked or stopped."""
    return row.get("state") in LIVE_STATES or now - (row.get("updated") or 0) < HOUR


def active_at(row: dict, written: Optional[float] = None) -> float:
    """When the chat was last active: its last prompt or reply, its last change of state, and for a live chat the
    last write to its transcript, or to a transcript of a subagent it runs (`written`), as Claude writes there while
    it works."""
    times = [row.get("last_activity"), row.get("updated")]
    if row.get("state") in LIVE_STATES:
        times.append(written)
    return max((float(t) for t in times if number(t)), default=0.0)


def asks(row: dict) -> bool:
    """Whether Claude's question or plan to approve waits for Charles in the chat's transcript (Relay's own reading,
    Host.transcripts.waits_for_charles)."""
    return waits_for_charles(row.get("transcript"))


def written_at(row: dict) -> Optional[float]:
    """When the chat's transcript was last written, or None when it can't be read."""
    try:
        return os.stat(row["transcript"]).st_mtime if row.get("transcript") else None
    except OSError:
        return None


class Background:
    """The background work a live chat's program runs, as Relay counts it when a restart waits for it
    (Host.transcripts.background_work, from `since` as Sessions.background has it): what Claude Code's records in the
    last TRANSCRIPT_TAIL bytes of the chat's transcript say of it, as Relay reads them, the end of the line cut at
    their start too. A busy chat's transcript grows all the time and runs to a hundred MB, so it isn't parsed afresh
    each time the screen reads: the first read takes those bytes, and each after only the lines written since,
    keeping what each line that names background work said while the line is among those bytes. The last line, while
    it's still being written, is kept and read whole once it ends. A transcript replaced or shrunk since is read from
    the top of its last TRANSCRIPT_TAIL bytes again, as is one that has grown by more than that; a chat whose program
    started again gets a new Background (Source)."""

    def __init__(self, path: Optional[str], since: float):
        self.path = path
        self.since = since
        self.seen = None      # the transcript as it was last read: its size, time and inode
        self.inode = None
        self.end = 0          # where its last line starts: everything before it has been read
        self.partial = b""    # that line, as far as it's written
        self.cut = False      # that line began before the first read did, so isn't one whole
        self.said = []        # (where its line starts, what it said: background_said) for each line that said any
        self.running = []

    def read(self) -> list:
        """The background work still running, oldest first: (its ID, "shell" or "agent") each. Nothing while the
        transcript can't be read."""
        if not self.path:
            return []
        try:
            with open(self.path, "rb") as stream:
                found = os.fstat(stream.fileno())
                seen = (found.st_size, found.st_mtime_ns, found.st_ino)
                if seen != self.seen:
                    read_to = self.end + len(self.partial)
                    if (found.st_ino != self.inode or found.st_size < read_to
                            or found.st_size - transcripts.TRANSCRIPT_TAIL > read_to):
                        self._start(stream, found)
                    stream.seek(self.end + len(self.partial))
                    self._take(stream.read())
                    self.running = self._running(stream)
                    self.seen = seen
        except OSError:
            self.seen = self.inode = None
            self.running = []
        return self.running

    def _start(self, stream, found) -> None:
        """Read from the top: from the start of the transcript's last TRANSCRIPT_TAIL bytes, as Relay reads it."""
        self.inode = found.st_ino
        self.end = max(0, found.st_size - transcripts.TRANSCRIPT_TAIL)
        self.partial, self.said = b"", []
        self.cut = not _starts_line(stream, self.end)

    def _take(self, data: bytes) -> None:
        """The lines read, from the start of the last: what each that ends says of background work, kept with where
        it starts; the last, which hasn't, kept to be read with what follows."""
        *lines, self.partial = (self.partial + data).split(b"\n")
        for raw in lines:
            said = None if self.cut else _said(raw)  # a line cut where the first read began isn't whole
            if said:
                self.said.append((self.end, said))
            self.cut = False
            self.end += len(raw) + 1

    def _running(self, stream) -> list:
        """What the transcript's last TRANSCRIPT_TAIL bytes hold, as background_work reads them: the end of the line
        cut at their start, the lines that start in them, and the last, though it hasn't ended."""
        size = self.end + len(self.partial)
        start = max(0, size - transcripts.TRANSCRIPT_TAIL)
        self.said = [(at, said) for at, said in self.said if at >= start]
        said = [said for _, said in self.said]
        if not _starts_line(stream, start):
            said.insert(0, _said_from(stream, start, size))
        if self.partial and not self.cut and self.end >= start:
            said.append(_said(self.partial))
        return background_running((each for each in said if each), self.since)

    def work(self) -> Work:
        """The work, counted, and when the subagents among it last wrote their transcripts."""
        running = self.read()
        agents = [task for task, kind in running if kind == "agent"]
        return Work(len(agents), len(running) - len(agents), subagents_written(self.path, agents))


def _starts_line(stream, at: int) -> bool:
    """Whether a line of the transcript starts at the byte `at`."""
    if at == 0:
        return True
    stream.seek(at - 1)
    return stream.read(1) == b"\n"


def _said_from(stream, at: int, size: int) -> Optional[tuple]:
    """What the transcript's line holding the byte `at` says of background work from there to its end, as _tail reads
    the line cut at the start of what it reads (_said). Only a record says any, and a record starts with {, after any
    spaces: a line of a photo's MBs that starts otherwise isn't read to its end."""
    stream.seek(at)
    return _said(_rest_of_line(stream, at, size)) if stream.read(1) in (b"{", b" ", b"\t", b"\r") else None


def _rest_of_line(stream, at: int, size: int) -> bytes:
    """The transcript from the byte `at` to the end of its line, or to `size` at most."""
    stream.seek(at)
    rest = b""
    while len(rest) < size - at:
        chunk = stream.read(min(65536, size - at - len(rest)))
        if not chunk:
            break
        if b"\n" in chunk:
            return rest + chunk[:chunk.index(b"\n")]
        rest += chunk
    return rest


def _said(raw: bytes) -> Optional[tuple]:
    """What a line of a transcript says of background work (background_said), or None when it says none or doesn't
    read as a record."""
    line = record(raw)
    said = background_said(line) if line is not None else None
    return said if said and (said[0] or said[1]) else None


def subagents_written(transcript: Optional[str], agents: list) -> Optional[float]:
    """When the subagents' transcripts were last written, or None when none can be read. Claude Code 2.1.332 keeps
    each beside the chat's, in <project>/<session-id>/subagents/agent-<agentId>.jsonl."""
    if not transcript:
        return None
    folder = Path(transcript).with_suffix("") / "subagents"
    times = []
    for agent in agents:
        try:
            times.append(os.stat(folder / f"agent-{agent}.jsonl").st_mtime)
        except OSError:
            continue
    return max(times, default=None)


def background(row: dict) -> Work:
    """The background work the live chat's program runs (Background), read afresh."""
    return Background(row.get("transcript"), background_since(row)).work()


def chats(rows: list, windows: dict, served: list, now: float, waits: Callable[[dict], bool] = asks,
          written: Callable[[dict], Optional[float]] = written_at, work: Callable[[dict], Work] = background) -> list:
    """The chats the list shows (shown), newest activity first. `windows` is Relay's tmux windows by name, each
    (its ID, whether its program has ended), and `served` the folders table's rows. A question can wait only in a
    turn, so only a running chat's transcript is read for one; background work runs in a chat's program, so only a
    live chat's is read for it (`work`)."""
    folders = {Path(folder["path"]).resolve(): folder for folder in served}
    found = []
    for row in rows:
        if not shown(row, now):
            continue
        in_apps = row.get("remote") == "server"
        served_by = folders.get(folder_of(row.get("cwd"), list(folders))) if in_apps else None
        if in_apps:
            window = windows.get(server_window(served_by)) if served_by else None
        else:
            window = windows.get(row["id"])  # a chat window is named after its chat
        live = row.get("state") in LIVE_STATES
        doing = work(row) if live else Work()
        latest = max((at for at in (written(row), doing.written) if at is not None), default=None)
        found.append(Chat(id=row["id"], title=row.get("title"), folder=folder_name(row.get("cwd")) or "-",
                          state=chat_state(row, row.get("state") == "running" and waits(row)),
                          active=active_at(row, latest), live=live,
                          in_apps=in_apps, server=served_by["name"] if served_by else None,
                          window=window[0] if window else None, agents=doing.agents, shells=doing.shells))
    return sorted(found, key=lambda chat: (-chat.active, chat.id))


TITLE_KEPT = 20  # the columns a chat's title keeps: its row's note of background work shortens, then goes, first


def work_columns(chats) -> tuple:
    """How wide the chat rows' column for the background work their programs run is (work_words), in full words and
    in short ones: as wide as the longest, and as ten subagents' words, so a count passing ten moves nothing. (0, 0)
    when no chat runs any."""
    counts = [(chat.agents, chat.shells) for chat in chats if chat.agents or chat.shells]
    if not counts:
        return 0, 0
    return tuple(max(len(work_words(agents, shells, short)) for agents, shells in counts + [(10, 0)])
                 for short in (False, True))


def chat_line(chat: Chat, now: float, width: int, folder_width: int, work: tuple = (0, 0)) -> list:
    """The chat's row, as (text, tone) parts: its mark, state, folder, title, the background work its program runs,
    where it runs and how long ago it was active, `width` wide. The work shows in a column of the list's (`work`, its
    widths: work_columns), in the working colour: in full words while the title keeps TITLE_KEPT columns, else in
    short ones, else not at all. A chat at rest is dimmed whole."""
    tone = TONES.get(chat.state)
    left = [("  ", None), (DOT, tone), (" ", None), (f"{chat.state:<9}", tone), ("  ", None),
            (f"{chat.folder:<{folder_width}}", None), ("  ", None)]
    right = f"  {IN_APPS if chat.in_apps else '':<12}  {ago(now - chat.active):>4}"
    room = width - sum(len(part) for part, _ in left) - len(right)
    note = []
    for short, column in zip((False, True), work):
        if column and room - 2 - column >= TITLE_KEPT:
            note = [("  ", None), (f"{work_words(chat.agents, chat.shells, short):<{column}}", TONES["working"])]
            room -= 2 + column
            break
    title = cut(chat.title or "untitled", room).ljust(max(0, room))
    line = left + [(title, None if chat.title else "dim")] + note + [(right, None)]
    return line if chat.live else [(part, "dim") for part, _ in line]


# Folders

class FolderRow(NamedTuple):
    name: str
    path: str
    state: str             # serving, starting, blocked, error or stopped
    detail: str            # Relay Host's words on it: why it's blocked, what went wrong
    window: Optional[str]  # its server's window


def folder_rows(served: list, states: dict, windows: dict) -> list:
    """One row per served folder, in the folders table's order, each as Relay Host last said of its server (`states`,
    from its folder.state events: the daemon keeps the state itself in memory). A folder it has said nothing of is
    stopped, and so is one it last saw serving whose server's window has gone or ended since."""
    rows = []
    for folder in served:
        said = states.get(folder["name"]) or {}
        window = windows.get(server_window(folder))
        state = said.get("state") or "stopped"
        if state == "serving" and (window is None or window[1]):
            state = "stopped"
        rows.append(FolderRow(folder["name"], folder["path"], state, said.get("detail") or "",
                              window[0] if window else None))
    return rows


def homely(text: str) -> str:
    """The mini's home folder as ~, as the panel shows Relay Host's words."""
    return re.sub(r"/Users/[^/\s]+", "~", text)


def folder_line(folder: FolderRow, width: int, folder_width: int) -> list:
    """The folder's row, as (text, tone) parts: its mark, state, name, and Relay Host's words on it, `width` wide at
    most."""
    tone = TONES.get(folder.state)
    left = [("  ", None), (DOT, tone), (" ", None), (f"{folder.state:<9}", tone), ("  ", None)]
    if not folder.detail:
        return left + [(folder.name, None)]
    left += [(f"{folder.name:<{folder_width}}", None), ("  ", None)]
    return left + [(cut(homely(folder.detail), width - sum(len(part) for part, _ in left)), None)]


# The header

class Snapshot(NamedTuple):
    """What one frame of the screen shows, as Source.read found it."""
    now: float
    answering: bool = True             # Relay Host's API answers
    unreadable: Optional[str] = None   # why Relay Host's records can't be read, when they can't
    plans: tuple = ()                  # as Plans.objects() gives them
    version: Optional[str] = None      # the Claude Code Relay runs
    transfer: Optional[dict] = None    # the move or restart under way (Transfer.under_way)
    chats: tuple = ()
    folders: tuple = ()
    log: tuple = ()                    # the last lines of host.log (recent)


def plan_name(plan: dict) -> str:
    """The plan's label, or "Plan B" for one without, as the panel names it."""
    label = (plan.get("label") or "").strip()
    return label or f"Plan {plan['id'].upper()}"


def used(window, now: float) -> str:
    """The share of a usage window used, rounded down as Claude's /usage reads it, or ? when there's no reading, or
    the window has reset since it."""
    if not isinstance(window, dict) or not number(window.get("usedPercentage")):
        return "?"
    if number(window.get("resetsAt")) and window["resetsAt"] <= now:
        return "?"
    return f"{int(min(100.0, max(0.0, window['usedPercentage'])))}%"


def account(plans: tuple, now: float) -> str:
    """The account everything runs on, its week, and each model's own week its reading has, by name, as the panel
    lists them: "c.liu0309 active (week 2%, Fable 3%)"."""
    current = next((plan for plan in plans if plan.get("current")), None)
    if current is None:
        return "no account yet"
    usage = current.get("usage") or {}
    models = usage.get("models") if isinstance(usage.get("models"), dict) else {}
    weeks = [f"week {used(usage.get('sevenDay'), now)}"]
    weeks += [f"{name} {used(models[name], now)}" for name in sorted(models)]
    return f"{plan_name(current)} active ({', '.join(weeks)})"


def serving(folders: tuple) -> str:
    """How many of the folders serve: "5 folders serving", or "4 of 5 folders serving"."""
    count = sum(folder.state == "serving" for folder in folders)
    if not folders:
        return "no folders served"
    if count == len(folders):
        return f"{count} folder{'' if count == 1 else 's'} serving"
    return f"{count} of {len(folders)} folders serving"


def under_way(transfer: Optional[dict], plans: tuple) -> Optional[str]:
    """The move or restart under way, as the panel says it (HostStore.waitReason)."""
    if not transfer:
        return None
    if transfer.get("reason") == "update":
        return "Claude Code is starting everything again for its update"
    if transfer.get("reason") == "settings":
        return "Relay is starting the folders again for a settings change"
    if transfer.get("relaunch"):
        return "Relay is starting everything again"
    target = transfer.get("target") or "?"
    return f"A move to {plan_name(next((plan for plan in plans if plan['id'] == target), {'id': target}))} is under way"


def sign_in_note(plan: dict, now: float) -> Optional[str]:
    """What the panel says in amber of the plan's sign-in (Plan.note): signed out, past its time, or within three
    days of it. None while it's fine."""
    if not plan.get("signedIn") or plan.get("status") == "signed_out":
        return "Signed out"
    expires = plan.get("loginExpiresAt")
    if not number(expires) or expires - now >= 3 * 86400:
        return None
    left = expires - now
    if left <= 0:
        return "Sign-in expired"
    if left < 86400:
        return f"Sign-in expires in {max(1, math.ceil(left / 3600))}h"
    days = int(left // 86400)
    return f"Sign-in expires in {days} day{'' if days == 1 else 's'}"


def problems(snap: Snapshot) -> list:
    """What's wrong, in the panel's words, with its tone: Relay Host not answering, or its records unreadable, in red;
    in amber, a move or restart under way, each folder blocked or in error, and each plan signed out, near or past
    its sign-in's end, or limited."""
    found = []
    if not snap.answering:
        found.append(("Relay Host not answering", "red"))
    if snap.unreadable:
        found.append((snap.unreadable, "red"))
    moving = under_way(snap.transfer, snap.plans)
    if moving:
        found.append((moving, "amber"))
    for folder in snap.folders:
        if folder.state in ("blocked", "error"):
            found.append((f"{folder.name}: {folder.state.capitalize()}", "amber"))
    for plan in snap.plans:
        note = sign_in_note(plan, snap.now)
        if note is None and plan.get("status") == "limited":
            note = "Limited"
        if note:
            found.append((f"{plan_name(plan)}: {note}", "amber"))
    return found


SEPARATOR = (" · ", "dim")


def header(snap: Snapshot) -> list:
    """The header line, as (text, tone) parts: Relay, its problems first, so a narrow terminal still shows them, then
    the active account and its week, the Claude Code Relay runs, and how many folders serve. Records that can't be
    read show only why."""
    parts = [(text, tone) for text, tone in problems(snap)]
    if not snap.unreadable:
        parts.append((account(snap.plans, snap.now), None))
        if snap.version:
            parts.append((f"Claude Code {snap.version}", None))
        parts.append((serving(snap.folders), None))
    line = [("Relay", "bold")]
    for part in parts:
        line += [SEPARATOR, part]
    return line


def fit(line: list, width: int) -> list:
    """The line's parts in `width` characters at most, the last one kept cut short with an ellipsis."""
    fitted, used = [], 0
    for text, tone in line:
        if used + len(text) <= width:
            fitted.append((text, tone))
            used += len(text)
            continue
        if width - used > 0:
            fitted.append((cut(text, width - used), tone))
        break
    return fitted


# Recent activity: host.log

class LogLine(NamedTuple):
    time: str              # HH:MM, as the log has it
    text: str              # what happened, each chat named by its title
    tone: Optional[str]    # amber for a warning, red for an error


# A record's first line: when, its level, its logger and what it says. A line that doesn't start so is part of the
# record above, as a traceback is, and isn't shown.
RECORD = re.compile(r"^\d{4}-\d\d-\d\d (\d\d:\d\d):\d\d(?:[,.]\d+)? ([A-Z]+) \S+ ?(.*)$", re.M)
CHAT_ID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
LOG_TONES = {"WARNING": "amber", "ERROR": "red", "CRITICAL": "red"}
LOG_TITLE = 40          # a title in a log line is cut to this
LOG_READ = 64 * 1024    # how much of host.log's end is read at first
LOG_READ_MOST = 4 * 1024 * 1024


def log_tail(path: Path, count: int = LOG_LINES) -> str:
    """The end of host.log, from the start of a line, holding its last `count` records if it has them: its last
    LOG_READ bytes, or more, up to LOG_READ_MOST, for records that run long. Empty when there's no log."""
    try:
        with open(path, "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            read = LOG_READ
            while True:
                start = max(0, size - read)
                stream.seek(start)
                text = stream.read(size - start).decode("utf-8", "replace")
                if start > 0:
                    text = text.partition("\n")[2]  # the first line read may have been cut
                if start == 0 or read >= LOG_READ_MOST or len(RECORD.findall(text)) >= count:
                    return text
                read *= 4
    except OSError:
        return ""


def humanize(text: str, titles: dict) -> str:
    """A log line's chat IDs as their titles, quoted and cut to about LOG_TITLE characters, and a chat Relay knows
    no title for by the short ID the command line takes. Nothing else of a chat: the log holds no prompt or reply."""
    def name(found):
        title = titles.get(found.group(0)) or titles.get(found.group(0).lower())
        return f'"{cut(title, LOG_TITLE)}"' if title else found.group(0)[:8]
    return CHAT_ID.sub(name, text)


def recent(text: str, titles: dict, count: int = LOG_LINES) -> list:
    """The last `count` records of host.log's `text`, each its time, what it says without the logger's prefix, and
    its tone."""
    return [LogLine(time, humanize(said.rstrip(), titles), LOG_TONES.get(level))
            for time, level, said in RECORD.findall(text)[-count:]]


# What Enter shows, and ← → step through

class Live(NamedTuple):
    key: str      # the list's item: chat:<id> or folder:<name>
    window: str   # the window that shows it
    label: str    # what the bottom line names it by


def keys(snap: Snapshot) -> list:
    """The list's items, in its order: the chats, then the folders."""
    return [f"chat:{chat.id}" for chat in snap.chats] + [f"folder:{folder.name}" for folder in snap.folders]


def label(chat: Chat) -> str:
    """What the bottom line names a chat by while it's watched: its title, or for one in claude.ai the server it runs
    in, which is what shows."""
    title = cut(chat.title or f"untitled chat {chat.id[:8]}", 60)
    return f'{chat.server} server (for "{title}")' if chat.in_apps else title


def lives(snap: Snapshot) -> list:
    """The list's items that have a window to show, in its order: what ← → step through."""
    found = [Live(f"chat:{chat.id}", chat.window, label(chat)) for chat in snap.chats if chat.window]
    return found + [Live(f"folder:{folder.name}", folder.window, f"{folder.name} server")
                    for folder in snap.folders if folder.window]


def opening(snap: Snapshot, key: str) -> tuple:
    """What Enter on the list's item `key` does: the items ← → step through (lives), the place of this one among them,
    or None when it has nothing to show, and the one-line note to show first, or None. A chat in claude.ai shows its
    folder's server, which has its own screen, and the note says so."""
    found = lives(snap)
    start = next((n for n, live in enumerate(found) if live.key == key), None)
    chat = next((chat for chat in snap.chats if f"chat:{chat.id}" == key), None)
    folder = next((folder for folder in snap.folders if f"folder:{folder.name}" == key), None)
    note = None
    if chat is not None and chat.in_apps:
        runs = "runs" if chat.live else "ran"
        if chat.server is None:
            note = f"This chat {runs} in a folder Relay doesn't serve now; its full screen is in Claude's apps."
        elif chat.window is None:
            note = (f"This chat {runs} inside the {chat.server} server, which has no window now; its full screen is "
                    "in Claude's apps.")
        else:
            note = f"This chat {runs} inside the {chat.server} server; its full screen is in Claude's apps."
    elif chat is not None and chat.window is None:
        note = "This chat has no screen to watch: its window has closed."
    elif folder is not None and folder.window is None:
        note = f"The {folder.name} server has no window to watch now."
    return found, start, note


# The screen

class Line(NamedTuple):
    parts: list             # (text, tone)
    selected: bool = False  # the item Enter would watch


CHOSEN = "›"  # in the first column of the item Enter would watch
FOOTER = [("↑↓", "bold"), (" choose · ", None), ("Enter", "bold"), (" watch live · ", None),
          ("q", "bold"), (" quit", None)]


def screen(snap: Snapshot, selected: Optional[str], width: int, height: int, note: Optional[str] = None) -> list:
    """The screen's lines, `height` of them, top to bottom: the header, the chats, the folders, the last lines of
    host.log, a note when there is one, and the keys. When it's too short, host.log's lines go first, then the list
    scrolls to keep the item Enter would watch (`selected`) in view."""
    width = max(1, width)
    folder_width = min(20, max([5] + [len(chat.folder) for chat in snap.chats]
                               + [len(folder.name) for folder in snap.folders]))
    work = work_columns(snap.chats)
    rows = [([("Chats", "bold"), (" · live, or active in the last hour", "dim")], None)]
    rows += [(chat_line(chat, snap.now, width, folder_width, work), f"chat:{chat.id}") for chat in snap.chats] or [
        ([("  No chat is live or was active in the last hour.", "dim")], None)]
    rows += [([], None), ([("Folders", "bold")], None)]
    rows += [(folder_line(folder, width, folder_width), f"folder:{folder.name}") for folder in snap.folders] or [
        ([("  Relay serves no folders yet.", "dim")], None)]
    listed = [Line(fit(chosen(parts), width), True) if key is not None and key == selected
              else Line(fit(parts, width)) for parts, key in rows]
    activity = [Line([]), Line([("Recent activity", "bold")])]
    activity += [Line(fit([("  " + line.time + "  ", "dim"), (line.text, line.tone)], width)) for line in snap.log] or [
        Line([("  Nothing in host.log yet.", "dim")])]
    room = height - 4  # all but the header, the line under it, the note and the footer
    spare = room - len(listed)
    activity = activity[:spare] if spare >= 3 else []  # its title and at least one line, or none of it
    view = max(0, room - len(activity))
    if len(listed) > view:
        at = next((n for n, line in enumerate(listed) if line.selected), 0)
        top = max(0, min(at - view + 1, len(listed) - view))
        listed = listed[top:top + view]
    body = listed + activity
    lines = [Line(fit(header(snap), width)), Line([])] + body + [Line([])] * max(0, room - len(body))
    lines += [Line(fit([(note, "cyan")], width) if note else []), Line(fit(FOOTER, width))]
    return lines[:max(0, height - 1)] + lines[-1:] if height > 0 else []


def chosen(parts: list) -> list:
    """An item's row with the mark of the one Enter would watch in its first column."""
    text, tone = parts[0]
    return [(CHOSEN + text[1:], tone)] + parts[1:]


# Reading it all, changing nothing

class ReadOnlyDB(HostDB):
    """host.db opened read-only (SQLite's mode=ro, and query_only besides), with HostDB's readers: the watch can write
    nothing through it. Opening it makes nothing either: no schema, no file, which HostDB itself would."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._local = threading.local()

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(f"file:{quote(str(self.path))}?mode=ro", uri=True, timeout=5, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            self._local.conn = conn
        return conn


def tmux_windows(cfg: HostConfig) -> dict:
    """Relay's tmux windows by name, each (its ID, whether its program has ended), as list-windows gives them. Empty
    while Relay's tmux server isn't running: the watch never starts it. Spaces part the fields, the name last: in a
    terminal that isn't UTF-8, as an SSH session can be, tmux prints a tab as _."""
    try:
        listed = subprocess.run([cfg.tmux_bin, "-L", cfg.socket, "list-windows", "-t", "=" + cfg.tmux_session, "-F",
                                 "#{window_id} #{pane_dead} #{window_name}"],
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for line in listed.stdout.splitlines() if listed.returncode == 0 else []:
        window_id, dead, name = (line.split(" ", 2) + ["", ""])[:3]
        found.setdefault(name, (window_id, dead == "1"))
    return found


def host_answers(cfg: HostConfig, timeout: float = 0.3) -> bool:
    """Whether Relay Host's API answers: any answer to a request with no token, which it refuses before it reads
    anything (Host.api.Handler._authorized). It answers one in milliseconds; one that takes the request and says
    nothing holds the screen's keys up `timeout` at most."""
    connection = http.client.HTTPConnection("127.0.0.1", cfg.api_port, timeout=timeout)
    try:
        connection.request("GET", "/v1/state")
        connection.getresponse().read()
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


class Source:
    """What each frame shows, read afresh: Relay Host's records in host.db, read-only and through Relay Host's own
    code, as GET /v1/state reads them; Relay's tmux windows; the end of host.log; and whether Relay Host answers.
    A folder's state is the daemon's, kept in its memory, so it's read from the folder.state events the daemon stores
    as it changes, the new ones each time."""

    def __init__(self, cfg: HostConfig, answers: Callable[[HostConfig], bool] = host_answers):
        self.cfg = cfg
        self.answers = answers
        self.db: Optional[ReadOnlyDB] = None
        self._states = {}  # each folder's name: what its last folder.state event said
        self._seen = 0     # the last folder.state event read
        self._asked = {}   # a transcript: (its size, time and inode, whether a question in it waits for Charles)
        self._work = {}    # a live chat's ID: its Background, which reads on from where it last stopped

    def read(self) -> Snapshot:
        now = time.time()
        answering = self.answers(self.cfg)
        windows = tmux_windows(self.cfg)
        log = log_tail(self.cfg.logs / "host.log")
        if not self.cfg.db_path.exists():
            return Snapshot(now, answering, NEVER_RAN, log=tuple(recent(log, {})))
        try:
            sessions, plans, version, transfer, served = self._records()
        except sqlite3.Error as error:
            self.close()
            return Snapshot(now, answering, f"Relay Host's records can't be read: {error}", log=tuple(recent(log, {})))
        asked, self._asked = self._asked, {}
        readers, self._work = self._work, {}
        listed = chats([row for row in sessions if not row.get("archived")], windows, served, now,
                       waits=lambda row: self._waits(row, asked), work=lambda row: self._background(row, readers))
        titles = {}
        for row in sessions:
            if row.get("transcript"):
                titles[Path(row["transcript"]).stem] = row.get("title")  # the conversation's own ID, after a /clear
            titles[row["id"]] = row.get("title")
        return Snapshot(now, answering, None, tuple(plans), version, transfer, tuple(listed),
                        tuple(folder_rows(served, self._states, windows)), tuple(recent(log, titles)))

    def _records(self) -> tuple:
        """Every session, the plans, the Claude Code Relay runs, the move under way and the served folders, at one
        moment, and the folder.state events since the last read."""
        if self.db is None:
            self.db = ReadOnlyDB(self.cfg.db_path)
        db = self.db
        plans = Plans(db, self.cfg, HostTmux(self.cfg, starts_server=False))
        with db.snapshot():
            sessions = db.rows("sessions")
            objects = plans.objects()
            version = Updater(db, self.cfg, plans, None, None).status()["version"]
            transfer = Transfer(db, self.cfg, None, plans).under_way()
            served = Folders(db, self.cfg).rows()
            self._fold(db)
        return sessions, objects, version, transfer, served

    def _fold(self, db: ReadOnlyDB) -> None:
        """What each folder.state event since the last read says of its folder: the last one of each is its state."""
        if db.last_seq() < self._seen:  # another store since the last read
            self._states, self._seen = {}, 0
        for seq, data in db.conn().execute("SELECT seq, data FROM events WHERE type = 'folder.state' AND seq > ? "
                                           "ORDER BY seq", (self._seen,)):
            self._seen = seq
            try:
                folder = (json.loads(data) or {}).get("folder")
            except (ValueError, AttributeError):
                continue
            if isinstance(folder, dict) and folder.get("name"):
                self._states[folder["name"]] = folder

    def _waits(self, row: dict, asked: dict) -> bool:
        """Whether a question or a plan to approve waits for Charles in the running chat (asks), read again only once
        its transcript has changed since the last read, which `asked` holds."""
        path = row.get("transcript")
        try:
            found = os.stat(path) if path else None
        except OSError:
            found = None
        if found is None:
            return False
        signature = (found.st_size, found.st_mtime_ns, found.st_ino)
        kept = asked.get(path)
        waits = kept[1] if kept is not None and kept[0] == signature else waits_for_charles(path)
        self._asked[path] = (signature, waits)
        return waits

    def _background(self, row: dict, readers: dict) -> Work:
        """The background work the live chat's program runs (Background), read on from where the last read, which
        `readers` holds, stopped; from the top for another transcript, or a program that started since (its
        `since`)."""
        path, since = row.get("transcript"), background_since(row)
        reader = readers.get(row["id"])
        if reader is None or (reader.path, reader.since) != (path, since):
            reader = Background(path, since)
        self._work[row["id"]] = reader
        return reader.work()

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None


# Watching one thing live

HINT = " · ← → other chats and folders · q or Esc back to the list"
PLAIN_HINT = " - <- -> other chats and folders - q or Esc back to the list"  # for a terminal that isn't UTF-8
# Said on the bottom line while the terminal shows less than the whole window and its status line.
SMALL = ("#{?#{||:#{e|<:#{client_width},#{window_width}},#{e|<:#{client_height},#{e|+:#{window_height},1}}},"
         "#[fg=colour214]make this window bigger to see the whole screen,}")
# The whole bottom line: the hint on the left and SMALL on the right, with no list of Relay's windows between them.
STATUS = ("#[align=left]#{T;=/#{status-left-length}:status-left}"
          "#[align=right]#{T;=/#{status-right-length}:status-right}")
LABEL = 120  # the most of an item's label the bottom line names it by: what keeps a tmux call small
WATCH_SESSION = re.compile(r"relay-watch-(\d+)-\d+")


class WatchError(Exception):
    """Why the live view didn't open."""


def literal(text: str) -> str:
    """Text as a tmux status line shows it as it is: each # and % doubled, as tmux reads formats, styles and strftime
    there. A run of #s shows as one #, which doubling alone wouldn't keep as it is either."""
    return re.sub(r"#+", "##", text).replace("%", "%%")


class Watching:
    """Watching the list's items live, read-only: each item with a window (Live) gets a tmux session of the watch's
    own, relay-watch-<pid>-<n>, grouped with Relay's, its current window the item's, so choosing a window never moves
    Relay's own session. Each has its own key table, named after it, which only it uses (the key-table session option):
    q, Esc, Ctrl-C and d detach, and ← → switch the client to the session of the item before or after it, the commands
    a read-only client may run. Each has its own bottom line, through session options only, and no prefix key, so no
    other binding of tmux's can reach Relay's session. Nothing is bound in the root table, which Relay's other clients
    use.

    The client attaches read-only and ignore-size. tmux ignores the size of a client that says ignore-size only while
    another client attached is sized, so a control-mode client of the watch's own sized 200 by 50, as Relay's windows
    are (Host.tmux), attaches first: with it there, the windows keep their size whatever the terminal's. Closing kills
    the sessions, which leaves the windows, as they are Relay's session's too, and their key tables, and the control
    client goes with them."""

    def __init__(self, cfg: HostConfig, lives: list, start: int, size: tuple = (WIDTH, HEIGHT), plain: bool = False):
        self.cfg = cfg
        self.lives = lives
        self.start = start
        self.size = size
        self.hint = PLAIN_HINT if plain else HINT  # tmux draws ← as _ in a terminal that isn't UTF-8
        self.base = f"relay-watch-{os.getpid()}"
        self.anchor: Optional[subprocess.Popen] = None

    def name(self, n: int) -> str:
        return f"{self.base}-{n}"

    def _tmux(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*self._client(), *args], capture_output=True, text=True, timeout=15)

    def _client(self) -> list:
        """tmux on Relay's socket, with -N: no command of the watch's starts Relay's tmux server, as new-session would
        with none running."""
        return [self.cfg.tmux_bin, "-N", "-L", self.cfg.socket]

    def commands(self) -> list:
        """tmux's commands for every session: for each item one command line, `;` between its commands. Each goes in a
        call of its own, as tmux refuses a client's command line of about 16 KB, which one line for every item reaches
        at ten. An item's line is about 1.5 KB, its label cut to LABEL characters first, whatever the number of items."""
        count, lines = len(self.lives), []
        for n, live in enumerate(self.lives):
            name, target = self.name(n), f"={self.name(n)}:"
            options = (("key-table", name), ("prefix", "None"), ("prefix2", "None"), ("destroy-unattached", "off"),
                       ("status", "on"), ("status-style", "bg=colour236,fg=colour252"), ("status-left-length", "300"),
                       ("status-left", "Watching: " + literal(cut(live.label, LABEL)) + self.hint),
                       ("status-right-length", "60"), ("status-right", SMALL), ("status-format[0]", STATUS))
            words = ["new-session", "-d", "-s", name, "-t", "=" + self.cfg.tmux_session, ";",
                     "select-window", "-t", target + live.window, ";"]
            for option, value in options:
                words += ["set-option", "-t", target, option, value, ";"]
            for key in ("q", "Escape", "C-c", "d"):  # with no prefix key, Ctrl-b d, as before, comes back too
                words += ["bind-key", "-T", name, key, "detach-client", ";"]
            for key, step in (("Left", -1), ("Right", 1)):
                words += ["bind-key", "-T", name, key, "switch-client", "-t", "=" + self.name((n + step) % count), ";"]
            lines.append(words[:-1])
        return lines

    def open(self) -> str:
        """Make the sessions, and attach the control client that keeps the windows' size. The session to attach to.
        WatchError when that can't be done. However it ends short, that or any other error, or a signal, nothing of
        it is left (close)."""
        self.clear()
        try:
            for line in self.commands():
                made = self._tmux(*line)
                if made.returncode != 0:
                    raise WatchError("Relay's tmux server isn't running, so there's nothing to watch."
                                     if self._tmux("has-session", "-t", "=" + self.cfg.tmux_session).returncode != 0
                                     else f"tmux couldn't open it: {made.stderr.strip()[-200:]}")
            self.anchor = subprocess.Popen([*self._client(), "-C", "attach-session", "-f", "no-output", "-t",
                                            "=" + self.name(0)], env=unnested(), stdin=subprocess.PIPE,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                self.anchor.stdin.write(f"refresh-client -C {self.size[0]}x{self.size[1]}\n".encode())
                self.anchor.stdin.flush()
            except OSError:
                pass  # it has ended already, which the wait below finds
            deadline = time.monotonic() + 5.0
            sized = f"1 {self.size[0]}"
            while sized not in self._tmux("list-clients", "-t", "=" + self.name(0), "-F",
                                          "#{client_control_mode} #{client_width}").stdout.splitlines():
                if time.monotonic() > deadline or self.anchor.poll() is not None:
                    raise WatchError("Relay's windows couldn't be held at their size, so the live view didn't open.")
                time.sleep(0.02)
            return self.name(self.start)
        except BaseException:
            self.close()
            raise

    def attach_argv(self) -> list:
        """The command that watches: tmux attached read-only, its size ignored, to the session of the item chosen."""
        return [*self._client(), "attach-session", "-f", "read-only,ignore-size", "-t", "=" + self.name(self.start)]

    def attach(self) -> Optional[str]:
        """Watch, in this terminal, until q or Esc. None once tmux came back as it does then; else what to say on the
        list, in tmux's words, as when the session had gone before it could attach. One killed while it's watched
        ends as q does: tmux says [exited] and nothing else."""
        done = subprocess.run(self.attach_argv(), env=unnested(), stderr=subprocess.PIPE)
        if done.returncode == 0:
            return None
        said = " ".join(done.stderr.decode("utf-8", "replace").split())[-200:]
        return f"tmux stopped showing it: {said}" if said else f"tmux stopped showing it (status {done.returncode})."

    def close(self) -> None:
        """Kill the sessions and their key tables, and so detach the control client: each step tried whatever the one
        before did, but no more of tmux's once it has hung (the next watch clears what's left), and SIGHUP and SIGTERM
        held till it's done (held_signals)."""
        with held_signals():
            for n in range(len(self.lives)):
                try:
                    self._end(self.name(n))
                except subprocess.TimeoutExpired:
                    break
                except (OSError, subprocess.SubprocessError):
                    continue
            if self.anchor is not None:
                try:
                    self.anchor.stdin.close()
                except OSError:
                    pass
                try:
                    self.anchor.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.anchor.kill()
                    self.anchor.wait()
                self.anchor = None

    def clear(self) -> None:
        """Kill what a watch that ended without closing left, a crash say, and what this process's own last one did:
        sessions of a watch whose process has gone, and their key tables. Another watch's, still running, stays."""
        listed = self._tmux("list-sessions", "-F", "#{session_name}")
        for name in listed.stdout.split() if listed.returncode == 0 else []:
            found = WATCH_SESSION.fullmatch(name)
            if found and (int(found.group(1)) == os.getpid() or not running(int(found.group(1)))):
                self._end(name)

    def _end(self, name: str) -> None:
        self._tmux("kill-session", "-t", "=" + name)
        self._tmux("unbind-key", "-a", "-T", name)


def live(watching: Watching, leave: Callable[[], None]) -> Optional[str]:
    """Watch live until q or Esc, once `leave` has given the terminal over to tmux (curses.endwin). None, or what to
    say on the list once back: why the view didn't open, or why tmux stopped showing it. However it ends, an error or
    a signal, nothing of the watch's stays in Relay's tmux."""
    try:
        watching.open()  # which closes what it made when it fails
    except WatchError as error:
        return str(error)
    except (OSError, subprocess.SubprocessError) as error:
        return f"tmux couldn't open it: {error}"
    try:
        leave()
        return watching.attach()
    except (OSError, subprocess.SubprocessError) as error:
        return f"tmux couldn't show it: {error}"
    finally:
        watching.close()


TERMINATING = (signal.SIGHUP, signal.SIGTERM)


@contextmanager
def held_signals() -> Iterator[None]:
    """SIGHUP and SIGTERM held back while the block runs, and sent again after it, to the handler that was there: a
    second signal, as Terminal closing its window sends, can't cut clean-up short, and isn't lost either. Only the
    main thread can set handlers, so elsewhere nothing is held."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    came = []
    before = {sig: signal.signal(sig, lambda signum, frame: came.append(signum)) for sig in TERMINATING}
    try:
        yield
    finally:
        for sig, handler in before.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
        for sig in dict.fromkeys(came):
            os.kill(os.getpid(), sig)


def unnested() -> dict:
    """The environment for a tmux client of the watch's: without $TMUX, which a watch run in a pane of some tmux has,
    and which would have tmux refuse to attach inside it."""
    return {name: value for name, value in os.environ.items() if name != "TMUX"}


def running(pid: int) -> bool:
    """Whether a process has the pid."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# The screen in the terminal

NOTE_PAUSE = 1000  # ms: how long the note on a chat in claude.ai shows before its server does
NOTE_SECONDS = 4.0  # how long any other note shows
# What stands for each of the screen's own characters in a terminal that isn't UTF-8.
PLAIN = str.maketrans({DOT: "*", "·": "-", ELLIPSIS: ".", CHOSEN: ">", "↑": "^", "↓": "v",
                       "←": "<", "→": ">"})


def utf8_terminal() -> bool:
    """Whether curses draws UTF-8 here: the C library's own codeset, once the locale is set, which is what curses
    goes by. Not Python's encoding, which Python 3.9's UTF-8 mode makes UTF-8 in the C locale too."""
    try:
        return locale.nl_langinfo(locale.CODESET).replace("-", "").upper() == "UTF8"
    except (AttributeError, ValueError):
        return False


def columns(text: str) -> int:
    """How many columns of a terminal the text takes: two for a wide character, none for a combining one."""
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text: str, room: int) -> str:
    """As much of the text as fits in `room` columns."""
    if columns(text) <= room:
        return text
    kept = ""
    for character in text:
        if columns(kept + character) > room:
            break
        kept += character
    return kept


class Screen:
    """The live screen in curses: draws screen() every half second, reads afresh every REFRESH seconds, and takes the
    keys: ↑ ↓ (or k j) choose, Enter watches live (Watching), q quits."""

    def __init__(self, window, source: Source, cfg: HostConfig):
        self.window = window
        self.source = source
        self.cfg = cfg
        self.snap = Snapshot(time.time())
        self.selected: Optional[str] = None  # the item Enter would watch
        self.at = 0                          # and its place in the list
        self.note: Optional[tuple] = None    # (a note, until when it shows)
        self.due = 0.0                       # when the next read is
        self.utf8 = utf8_terminal()
        self.tones = self._tones()

    @staticmethod
    def _tones() -> dict:
        tones = {None: curses.A_NORMAL, "bold": curses.A_BOLD, "dim": curses.A_DIM}
        if not curses.has_colors():
            return dict(tones, green=curses.A_NORMAL, amber=curses.A_BOLD, red=curses.A_BOLD, cyan=curses.A_NORMAL)
        curses.start_color()
        amber = 214 if curses.COLORS >= 256 else curses.COLOR_YELLOW  # the bottom line's while watching
        colours = (("green", curses.COLOR_GREEN), ("amber", amber), ("red", curses.COLOR_RED),
                   ("cyan", curses.COLOR_CYAN))
        try:
            curses.use_default_colors()
            background = -1
        except curses.error:
            background = curses.COLOR_BLACK
        for n, (tone, colour) in enumerate(colours, 1):
            curses.init_pair(n, colour, background)
            tones[tone] = curses.color_pair(n)
        return tones

    def run(self) -> int:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.window.keypad(True)
        self.window.timeout(500)
        while True:
            if time.monotonic() >= self.due:
                self.read()
            self.draw()
            key = self.window.getch()
            if key in (ord("q"), ord("Q")):
                return 0
            if key in (curses.KEY_UP, ord("k")):
                self.move(-1)
            elif key in (curses.KEY_DOWN, ord("j")):
                self.move(1)
            elif key in (curses.KEY_ENTER, 10, 13):
                self.enter()

    def read(self) -> None:
        """Read everything afresh. A read that fails says why on the header, and the next tries again."""
        try:
            self.snap = self.source.read()
        except Exception as error:
            self.source.close()
            self.snap = Snapshot(time.time(), unreadable=f"Relay's records couldn't be read: {error}")
        self.due = time.monotonic() + REFRESH
        listed = keys(self.snap)
        if self.selected in listed:
            self.at = listed.index(self.selected)
        elif listed:  # gone from the list: the item now in its place
            self.at = min(self.at, len(listed) - 1)
            self.selected = listed[self.at]
        else:
            self.selected, self.at = None, 0

    def move(self, step: int) -> None:
        listed = keys(self.snap)
        if listed:
            self.at = max(0, min(len(listed) - 1, (listed.index(self.selected) if self.selected in listed else 0)
                                 + step))
            self.selected = listed[self.at]

    def say(self, note: str, seconds: float = NOTE_SECONDS) -> None:
        self.note = (note, time.monotonic() + seconds)

    def enter(self) -> None:
        """Watch the chosen item live, until q or Esc brings the list back. A chat in claude.ai shows its folder's
        server, once a note has said so; an item with nothing to show says why."""
        if self.selected is None:
            return
        found, start, note = opening(self.snap, self.selected)
        if start is None:
            self.say(note or "There's nothing to watch there.")
            return
        if note:
            self.say(note)
            self.draw()
            curses.napms(NOTE_PAUSE)
        try:
            said = live(Watching(self.cfg, found, start, plain=not self.utf8), curses.endwin)
        finally:
            self.due = 0.0  # read afresh once back
            self.window.clear()
            self.window.refresh()
        self.note = None
        if said:
            self.say(said)

    def draw(self) -> None:
        height, width = self.window.getmaxyx()
        note = self.note[0] if self.note and time.monotonic() < self.note[1] else None
        self.window.erase()
        for y, line in enumerate(screen(self.snap, self.selected, width, height, note)):
            x = 0
            reverse = curses.A_REVERSE if line.selected else 0
            for text, tone in line.parts:
                x = self.put(y, x, text, self.tones.get(tone, curses.A_NORMAL) | reverse, width)
            if line.selected:
                self.put(y, x, " " * (width - x), reverse, width)
        self.window.noutrefresh()
        curses.doupdate()

    def put(self, y: int, x: int, text: str, attributes: int, width: int) -> int:
        """Write the text at (y, x), as much as fits before the right edge. Where the next text goes."""
        if not self.utf8:
            text = text.translate(PLAIN).encode("ascii", "replace").decode("ascii")
        text = clip(text, width - x)
        if text:
            try:
                self.window.addstr(y, x, text, attributes)
            except curses.error:
                pass  # the bottom right corner, which curses can write but reports
        return x + columns(text)


def _leave(signum, frame) -> None:
    raise SystemExit(0)  # through curses.wrapper and Watching.close, which put everything back


def main(cfg: HostConfig, args: list, out, stdin) -> int:
    """python3 -m Host watch."""
    if args:
        out.write("usage: python3 -m Host watch\n")
        return 2
    if not (stdin.isatty() and out.isatty()):
        out.write("python3 -m Host watch draws a live screen, so it needs a terminal. Over SSH, give ssh -t.\n")
        return 2
    logging.getLogger("relay.host").addHandler(logging.NullHandler())  # nothing of Relay's prints over the screen
    try:
        locale.setlocale(locale.LC_ALL, "")  # so curses draws UTF-8 where the terminal is
    except locale.Error:
        pass  # a locale this Mac doesn't have: the screen's own characters fall back to plain ones (PLAIN)
    source = Source(cfg)
    before = {sig: signal.signal(sig, _leave) for sig in (signal.SIGHUP, signal.SIGTERM)}
    try:
        return curses.wrapper(lambda window: Screen(window, source, cfg).run())
    except KeyboardInterrupt:
        return 0
    finally:
        source.close()
        for sig, handler in before.items():
            signal.signal(sig, handler)
