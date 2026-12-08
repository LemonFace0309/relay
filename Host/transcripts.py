"""Claude Code's transcript of a conversation, as Relay reads it: the JSONL record it keeps under the account's
projects folder. Claude Code calls the format internal, so each reader takes only the fields it needs, skips a line it
can't read, and reads no more than the transcript's last TRANSCRIPT_TAIL bytes, but for the background work the chat's
program runs, which can have started anywhere in it (Background). A transcript that can't be read reads as nothing
written; with strict, only a missing one does, and any other read error raises (Host.release_check, where an error
must never read as Claude Code writing nothing)."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
import os
import re
import threading
import time
from typing import Iterator, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from Host.db import HostDB, update_session
from Host.ingest import cut_title, normalize, parse_iso, strip_wrapper
from Host.titles import readable_title

log = logging.getLogger("relay.host")

TRANSCRIPT_TAIL = 4 * 1024 * 1024
TRANSCRIPT_HEAD = 256 * 1024  # how much of its start first_prompt reads
CACHE_SECONDS = 2.0  # how long a read of a transcript is kept while the file stays as it was (_tail)
CACHE_FILES = 2      # and how many at once: a decision reads one chat's transcript over and over, then the next's
STOPPED_MARK = "[Request interrupted by user"  # how Claude Code 2.1.330 marks a turn stopped by hand, in its transcript
SYNTHETIC = "<synthetic>"  # the model Claude Code names on an assistant record of its own, not Claude's
FINISHED = ("stop_hook_summary", "turn_duration")  # what Claude Code records as a turn ends (2.1.330, 2.1.332)
# The reasons 2.1.330 gives with code 4090 that are Charles's own doing in Claude's apps: he ended, archived or deleted
# the chat there, or opened it on another device. Not its others, the session moving region with its organization and
# two failures of the connection ("Transport closed: …"), which it offers to reconnect.
ENDED_IN_APPS = ("this session was ended or archived from another device or app (code 4090)",
                 "it may have been deleted from another device or app (code 4090)",
                 "another connection took over this session")
RECONNECT = "run /remote-control to reconnect"  # how 2.1.330 ends a disconnect it offers to undo
# Claude Code's notification once a background task is over, which names it and its status (2.1.314, 2.1.330).
NOTIFIED = re.compile(r"<task-notification>.*?</task-notification>", re.S)
TASK_ID = re.compile(r"<task-id>([^<\s]+)</task-id>")
TASK_DONE = re.compile(r"<status>(?:completed|failed|killed|stopped)</status>")
# Its notification that an agent stopped with work of its own still running says "completed" too: only the summary
# says the agent isn't done (2.1.337). Looked for ahead of <result>, which holds the agent's own words.
WAITING = re.compile(r"<summary>(?:(?!</summary>).)*is waiting on its own background work</summary>", re.S)
# How long such an agent counts as running with nothing more said. On the mini, every one that did report an end did
# so within 9 hours (59 of them), and the rest, 17, never said more (9 December 2026).
WAITING_SECONDS = 12 * 3600
ASKS = ("AskUserQuestion", "ExitPlanMode")  # the tools whose call waits for Charles's answer, in any mode
# The tags Claude Code wraps around what it adds to a conversation that nobody asked, as 4,495 of its transcripts hold
# them: its reminders and caveats, a command's name, arguments and output, a shell command's input and output, a
# background task's notification, a scheduled task, another session's message, and an artifact someone else made. A
# prompt of Charles's own can start with any other tag: the desktop app's <pasted_content> around what he pasted, or
# "<div> is misaligned".
WRAPPERS = ("system-reminder", "local-command-caveat", "local-command-stdout", "local-command-stderr",
            "command-name", "command-message", "command-args", "bash-input", "bash-stdout", "bash-stderr",
            "task-notification", "scheduled-task", "cross-session-message", "artifact-content-authored-by-others")
# One of them and what it holds, to its end tag, or to the end of a text cut short.
WRAPPED = re.compile(r"<(" + "|".join(WRAPPERS) + r")(?:\s[^>]*)?>.*?(?:</\1>|\Z)", re.S)
NOTE = re.compile(r"\[[^\]\n]*\]")  # a note of Claude Code's own in brackets: "[This turn ended before it finished.]"
# When the usage limit that ended a turn resets, as Claude Code 2.1.3xx says it in its record of the error: a time in
# the zone it names ("resets 9am (America/New_York)", "resets 4:10am (Asia/Shanghai)"), and further out than a day,
# a date first ("resets Nov 6 at 5am (America/Toronto)"). A spend limit names no reset.
RESETS = re.compile(r"\bresets (?:(?P<month>[A-Za-z]{3}) (?P<day>\d{1,2})(?:, (?P<year>\d{4}))?(?: at|,) )?"
                    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s?(?P<half>[ap])m \((?P<zone>[^()\s]+)\)", re.I)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# What a line holds when it says anything of background work (background_said): the key of a call's result that
# names a task it started or set running in the background, quoted, as JSON writes every key, a notification about
# one, or TaskStop's result, which is all that says a task it stopped ended (2.1.335 sends no notification for it). A
# line without any of them isn't parsed for it (Background). The quotes make the search a third faster, and a text
# that only mentions a key doesn't match.
BACKGROUND_NAMES = (b'"backgroundTaskId"', b'"isAsync"', b'"resumedAgentId"', b'"persistent"', b"task-notification",
                    b"Successfully stopped task")
STOPPED = "Successfully stopped task: "  # how TaskStop's result begins, in its message, once it stopped one
READ_CHUNK = 4 * 1024 * 1024  # how much of a transcript Background reads at a time
READERS = 64  # the transcripts whose readers background_work keeps, the one asked about longest ago going first
_cache = {}  # path -> (its signature, when it was read, its records): _tail's, the read longest ago first
_cache_lock = threading.Lock()
_readers = {}  # path -> its Background: background_work's, the one asked about longest ago first
_readers_lock = threading.Lock()


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _tail(path: Optional[str], strict: bool = False) -> list:
    """The transcript's last lines, as many as fit in TRANSCRIPT_TAIL (the first may be cut short), each that reads as
    a JSON object. A line ends only at a newline: Claude Code writes U+2028 and U+2029 inside a record as they are, and
    splitting there, as str.splitlines does, would cut the record in two, so every reader would skip a prompt that
    holds one. One decision reads a transcript six or eight times over, so a read is kept for CACHE_SECONDS while the
    file stays as it was (its size, times and inode): the file is opened each time, and read and parsed again only
    once it has changed."""
    if not path:
        return []
    try:
        with open(path, "rb") as stream:
            found = os.fstat(stream.fileno())
            signature = (found.st_size, found.st_mtime_ns, found.st_ctime_ns, found.st_ino)
            now = time.monotonic()
            with _cache_lock:
                kept = _cache.get(path)
            if kept is not None and kept[0] == signature and now - kept[1] < CACHE_SECONDS:
                return kept[2]
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - TRANSCRIPT_TAIL))
            text = stream.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []
    records = [line for line in map(record, text.split("\n")) if line is not None]
    with _cache_lock:
        for gone in [name for name, (_, at, _) in _cache.items() if now - at >= CACHE_SECONDS]:
            del _cache[gone]
        _cache.pop(path, None)
        _cache[path] = (signature, now, records)
        while len(_cache) > CACHE_FILES:
            del _cache[next(iter(_cache))]  # the read longest ago
    return records


def first_prompt(path: Optional[str]) -> str:
    """What the chat was first asked, as its transcript's first user message says it (a long paste's wrapper
    removed), or "" for a transcript that can't be read or holds none in its first TRANSCRIPT_HEAD bytes."""
    if not path:
        return ""
    try:
        with open(path, "rb") as stream:
            head = stream.read(TRANSCRIPT_HEAD).decode("utf-8", "replace")
    except OSError:
        return ""
    for line in map(record, head.split("\n")[:-1] if len(head) >= TRANSCRIPT_HEAD else head.split("\n")):
        message = line.get("message") if line else None
        if line and line.get("type") == "user" and not line.get("isMeta") and isinstance(message, dict):
            text = normalize(strip_wrapper(_text_of(message.get("content"))))
            if text:
                return text
    return ""


def repair_titles(db: HostDB) -> list:
    """Retitle each chat whose stored title starts with a file's @-mention, as Relay titled chats started in Claude's
    apps with an attachment before it read them: from the transcript's first prompt, else from what the stored title
    holds past its mentions; with nothing readable, no title at all (a notice names the chat by its folder, and Relay
    names it itself when it brings it back). Each change is a session.updated event. The IDs retitled."""
    fixed = []
    for row in db.rows("sessions"):
        if not str(row.get("title") or "").lstrip().startswith("@"):
            continue
        try:
            title = cut_title(first_prompt(row.get("transcript"))) or cut_title(row["title"])
            if update_session(db, row["id"], title=title or None):
                fixed.append(row["id"])
        except Exception as error:  # startup goes on: this chat keeps its title, which readers show without the path
            log.warning("a title couldn't be repaired for session %s: %s", row.get("id"), type(error).__name__)
    return fixed


def record(raw) -> Optional[dict]:
    """One line of a transcript as every reader here takes it: the JSON object it holds, or None for a line that
    doesn't read as one, a line cut short among them, or one nested too deep for Python's JSON reader. Bytes are read
    as _tail reads them, as UTF-8, with U+FFFD for a byte that isn't."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    try:
        line = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return line if isinstance(line, dict) else None


def _records(path: Optional[str], strict: bool = False, reverse: bool = False,
             need_message: bool = True) -> Iterator[dict]:
    """The transcript's records (_tail), oldest first, or newest first with `reverse`: each line that reads as a JSON
    object, and with `need_message` only those that hold a message object. Any other line is skipped. Each is the
    one _tail keeps, which no reader changes."""
    lines = _tail(path, strict)
    for line in reversed(lines) if reverse else lines:
        if not need_message or isinstance(line.get("message"), dict):
            yield line


def _user_lines(path: Optional[str], strict: bool = False, reverse: bool = False) -> Iterator[dict]:
    """The transcript's user messages (_records)."""
    return (line for line in _records(path, strict, reverse) if line.get("type") == "user")


def transcript_has(path: Optional[str], text: str) -> bool:
    """Whether the conversation's transcript holds this prompt as a user message. Claude Code calls the format
    internal, so this reads only `type` and `message.content`."""
    target = normalize(text)
    return any(normalize(strip_wrapper(_text_of(line["message"].get("content")))) == target
               for line in _user_lines(path))


def _turn_mark(line: dict) -> Optional[str]:
    """What a user line in a transcript says of its turn: "stopped" for Claude Code's mark of a turn stopped by hand,
    "asked" for something you asked, which starts a turn, and None for the rest: tool results, Claude Code's own
    notes, and what commands printed."""
    if line.get("isMeta") or line.get("isCompactSummary"):
        return None
    content = line["message"].get("content")
    blocks = ([{"type": "text", "text": content}] if isinstance(content, str)
              else [b for b in content if isinstance(b, dict)] if isinstance(content, list) else [])
    texts = [_text_of(b.get("content")) if b.get("type") == "tool_result" else str(b.get("text") or "")
             for b in blocks if b.get("type") in ("text", "tool_result")]
    if any(text.lstrip().startswith(STOPPED_MARK) for text in texts):
        return "stopped"
    if any(b.get("type") == "tool_result" for b in blocks):
        return None
    if any(b.get("type") in ("image", "document") for b in blocks):
        return "asked"
    # What's left once Claude Code's own wrappers are gone was asked: a reminder can come before a prompt.
    text = WRAPPED.sub("", strip_wrapper("".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")))
    return "asked" if text.strip() and not NOTE.fullmatch(text.strip()) else None


def reply_blocks(path: Optional[str], text: str, strict: bool = False) -> list:
    """What Claude wrote after the prompt's last line in the transcript, until something else was asked or the turn
    was stopped: the content blocks of its messages (thinking, tool calls, text), in order. Empty until its reply
    has begun: Claude Code records each block once it's whole."""
    target, found, replying = normalize(text), [], False
    for line in _records(path, strict):
        content = line["message"].get("content")
        if line.get("type") == "user":
            if normalize(strip_wrapper(_text_of(content))) == target:
                found, replying = [], True
            elif _turn_mark(line) is not None:
                replying = False
        elif line.get("type") == "assistant" and replying:
            found += ([{"type": "text", "text": content}] if isinstance(content, str)
                      else [b for b in content if isinstance(b, dict)] if isinstance(content, list) else [])
    return found


def tool_results(path: Optional[str], text: str, strict: bool = False) -> list:
    """What each tool Claude called in reply to the prompt's last line in the transcript gave back, as Claude Code
    recorded its result, until something else was asked: the text of each, in order (Host.release_check)."""
    target, found, replying = normalize(text), [], False
    for line in _records(path, strict):
        if line.get("type") != "user":
            continue
        content = line["message"].get("content")
        if normalize(strip_wrapper(_text_of(content))) == target:
            found, replying = [], True
        elif _turn_mark(line) is not None:
            replying = False
        elif replying and isinstance(content, list):
            found += [_text_of(b.get("content")) for b in content
                      if isinstance(b, dict) and b.get("type") == "tool_result"]
    return found


def turn_ends(path: Optional[str], text: str, strict: bool = False) -> list:
    """What Claude Code recorded of its own after Claude's reply to the prompt's last line in the transcript, until
    something else was asked: the subtype of each `system` record, in order, as stop_hook_summary and turn_duration
    once the turn has ended. A block of Claude's after them carries the turn on, so only what follows the reply's last
    block counts. Empty while the reply hasn't begun (Host.release_check)."""
    target, found, after, answered = normalize(text), [], False, False
    for line in _records(path, strict, need_message=False):
        kind = line.get("type")
        if kind == "user" and isinstance(line.get("message"), dict):
            if normalize(strip_wrapper(_text_of(line["message"].get("content")))) == target:
                found, after, answered = [], True, False
            elif _turn_mark(line) is not None:
                after = False
        elif after and kind == "assistant":
            found, answered = [], True
        elif after and answered and kind == "system":
            found.append(line.get("subtype"))
    return found


def _answer(path: Optional[str], strict: bool = False) -> Optional[dict]:
    """The record that answers the transcript's last prompt, read back from its end: the last block of Claude's reply
    after it, or Claude Code's record of the API error that ended its turn (isApiErrorMessage, with the error's kind).
    None while nothing answers it. Claude Code's other records of its own are read past: it writes "No response
    requested." where a prompt got no answer, just before the next message."""
    for line in _records(path, strict, reverse=True):
        if line.get("type") == "assistant":
            if line["message"].get("model") == SYNTHETIC and not line.get("isApiErrorMessage"):
                continue
            return line
        if line.get("type") == "user" and _turn_mark(line) == "asked":
            return None
    return None


def reply_began(path: Optional[str], strict: bool = False) -> bool:
    """Whether Claude had begun to answer the transcript's last prompt: a block of Claude's reply is its answer
    (_answer), not an API error's record. Claude Code records each block once it's whole (thinking, a tool call, text).
    A turn stopped with a local Escape before its first block leaves the prompt last, with no stop mark (2.1.330 and
    2.1.332), so a prompt with nothing after it may be a turn still thinking or one stopped so. A stop from Claude's
    apps writes "[Request interrupted by user]" there even then (2.1.332, the mini), which turn_stopped reads."""
    answer = _answer(path, strict)
    return answer is not None and not answer.get("isApiErrorMessage")


def api_error(path: Optional[str], strict: bool = False) -> Optional[str]:
    """The kind of API error that ended the transcript's last turn, from Claude Code's record of it (_answer):
    "rate_limit" for a usage limit, "server_error" when the API couldn't be reached or the connection dropped,
    "invalid_request" when a request was blocked, or "" when it names none. None when no API error ended the turn:
    one Claude answered after, as a retry does, didn't."""
    answer = _answer(path, strict)
    if answer is None or not answer.get("isApiErrorMessage"):
        return None
    return answer["error"] if isinstance(answer.get("error"), str) else ""


def limit_stop(path: Optional[str], strict: bool = False) -> Optional[dict]:
    """Claude Code's record of the usage limit that ended the transcript's last turn (api_error's "rate_limit"): its
    `id` (its uuid, or its time where it has none), when it was written, and the `text` it showed, which says when the
    limit resets (limit_resets). None when no usage limit ended the turn, or its record names neither."""
    answer = _answer(path, strict)
    if answer is None or not answer.get("isApiErrorMessage") or answer.get("error") != "rate_limit":
        return None
    found = answer.get("uuid") or answer.get("timestamp")
    if not isinstance(found, str) or not found:
        return None
    return {"id": found, "time": _when(answer), "text": _text_of(answer["message"].get("content"))}


def limit_resets(text: str, stopped: Optional[float]) -> Optional[float]:
    """When the usage limit Claude Code's message says resets (RESETS), as Unix seconds, read in the zone it names
    relative to when the limit stopped the turn. A time alone is the first such time at or after the stop, from the
    minute it stopped in, as the message drops the seconds; a date without its year is the first such date then. None
    when the message names no reset that can be placed."""
    match = RESETS.search(text or "")
    if match is None or stopped is None or not 1 <= int(match["hour"]) <= 12:
        return None
    try:
        zone = ZoneInfo(match["zone"])
    except (ZoneInfoNotFoundError, ValueError):
        return None
    hour = int(match["hour"]) % 12 + (12 if match["half"].lower() == "p" else 0)
    minute = int(match["minute"] or 0)
    early = stopped - 60  # the start of the minute it stopped in, or before
    try:
        if match["month"] is None:
            when = datetime.fromtimestamp(stopped, zone).replace(hour=hour, minute=minute, second=0, microsecond=0)
            if when.timestamp() < early:
                when += timedelta(days=1)  # tomorrow's, at the same time of day whatever the clocks did
            return when.timestamp()
        month = MONTHS.index(match["month"].lower()) + 1
        year = int(match["year"] or datetime.fromtimestamp(stopped, zone).year)
        when = datetime(year, month, int(match["day"]), hour, minute, tzinfo=zone)
        if match["year"] is None and when.timestamp() < early:
            when = when.replace(year=year + 1)  # December's message for a reset in January
        return when.timestamp()
    except ValueError:  # no such month, or no such day in it
        return None


def _when(line: dict) -> Optional[float]:
    """When Claude Code wrote the transcript line, from its own timestamp."""
    return parse_iso(line.get("timestamp"))


def asked_since(path: Optional[str], since: float, ignore=()) -> bool:
    """Whether the transcript records something asked at or after `since`, by Claude Code's own time for the line,
    other than `ignore`, a prompt or a few: a prompt typed into a program that started then, say. A line with no time
    can't be placed, so it doesn't count."""
    left_out = {normalize(text) for text in ((ignore,) if isinstance(ignore, str) else ignore or ())}
    for line in _user_lines(path):
        when = _when(line)
        if when is None or when < since or _turn_mark(line) != "asked":
            continue
        if normalize(strip_wrapper(_text_of(line["message"].get("content")))) not in left_out:
            return True
    return False


def remote_said(path: Optional[str], since: float, strict: bool = False) -> list:
    """What Claude Code recorded of the chat's Remote Control at or after `since`, oldest first. Claude Code 2.1.330
    writes a bridge_status line to the transcript each time a run with --remote-control connects ("/remote-control is
    active · …"), and a resumed transcript keeps the lines of the runs before."""
    said = []
    for line in _records(path, strict, need_message=False):
        if (line.get("type") == "system" and line.get("subtype") == "bridge_status"
                and isinstance(line.get("content"), str) and (_when(line) or 0) >= since):
            said.append(line["content"])
    return said


def ended_in_apps(path: Optional[str], since: float = 0.0, strict: bool = False) -> bool:
    """Whether Claude Code recorded, at or after `since`, that Charles ended the chat in Claude's apps, with no
    bridge_status after it: 2.1.332 only disconnects such a chat's Remote Control, with a system record, "Remote
    Control disconnected — this session was ended or archived from another device or app (code 4090)", and its
    program runs on; so for a chat deleted there, or opened on another device (ENDED_IN_APPS). Never one it offers to
    reconnect, a failure of the connection. A run that connects again records a bridge_status (remote_said). With
    `since`, a line with no time can't be placed, so it doesn't count. Only Claude Code's own record counts: what
    Claude says or a tool prints is never a system record."""
    ended = False
    for line in _records(path, strict, need_message=False):
        if line.get("type") != "system" or not isinstance(line.get("content"), str):
            continue
        if since and (_when(line) or 0) < since:
            continue
        if line.get("subtype") == "bridge_status":
            ended = False
        elif _ended_line(line["content"]):
            ended = True
    return ended


def _ended_line(said: str) -> bool:
    """Whether Claude Code's disconnect line says Charles ended the chat in Claude's apps (ENDED_IN_APPS)."""
    return "(code 4090)" in said and RECONNECT not in said and any(reason in said for reason in ENDED_IN_APPS)


def turn_stopped(path: Optional[str], before: Optional[float] = None, strict: bool = False) -> bool:
    """Whether the transcript's last turn was stopped by hand: the last user line that either asks something or is
    Claude Code's stop mark is the mark. With `before`, the moment Relay began stopping the chat's program itself,
    only a mark made before then counts: one made later came from that stop or the program started after it, not
    from Charles. A mark with no time counts, as it can't be told apart. The format is Claude Code's own, so this
    only ever rules a turn out."""
    for line in _user_lines(path, strict, reverse=True):
        mark = _turn_mark(line)
        if mark == "stopped" and before is not None:
            when = _when(line)
            if when is not None and when >= before:
                continue
        if mark is not None:
            return mark == "stopped"
    return False


def turn_finished(path: Optional[str], strict: bool = False) -> bool:
    """Whether Claude Code recorded the transcript's last turn as over: after the last prompt, it writes what its
    Stop hooks did (stop_hook_summary), then how long the turn took (turn_duration), so a turn whose Stop hook never
    reached Relay still reads as finished. Something of Claude's after them carries the turn on, as a Stop hook that
    sends Claude back to work does; a turn an API error ended is the error's to say (api_error, Ruling 28). They count
    whenever they were written, even once Relay began stopping the chat's program: a program told to end writes
    nothing to its transcript (2.1.332), so they're a turn that really finished, in the moment before the stop or as
    its server let it finish."""
    finished = False
    for line in _records(path, strict, reverse=True, need_message=False):
        if line.get("type") == "system" and line.get("subtype") in FINISHED:
            finished = True
            continue
        if not isinstance(line.get("message"), dict):
            continue
        if line.get("type") == "assistant":
            if line["message"].get("model") == SYNTHETIC and not line.get("isApiErrorMessage"):
                continue
            return finished and not line.get("isApiErrorMessage")
        if line.get("type") == "user" and _turn_mark(line) == "asked":
            return finished
    return finished


def unanswered_since(path: Optional[str], strict: bool = False) -> Optional[float]:
    """When the transcript's last prompt was asked, by Claude Code's own time for it, while nothing has come after it:
    no block of Claude's, no API error, no stop mark and no record of the turn ending. None otherwise, or when its
    line has no time. A turn stopped with a local Escape before Claude's first block leaves the transcript so (2.1.330
    and 2.1.332), as does one still thinking; one stopped from Claude's apps gets its stop mark even then (2.1.332)."""
    for line in _records(path, strict, reverse=True, need_message=False):
        if line.get("type") == "system" and line.get("subtype") in FINISHED:
            return None
        if not isinstance(line.get("message"), dict):
            continue
        if line.get("type") == "assistant":
            if line["message"].get("model") == SYNTHETIC and not line.get("isApiErrorMessage"):
                continue
            return None
        if line.get("type") == "user":
            mark = _turn_mark(line)
            if mark == "asked":
                return _when(line)
            if mark == "stopped":
                return None
    return None


def waits_for_charles(path: Optional[str], strict: bool = False) -> bool:
    """Whether the transcript's last turn waits for Charles: a call Claude made after the last prompt, or the last
    mark, to a tool that asks him (a question, or a plan to approve) has nothing answering it yet. Claude Code records
    each call of a message as its own record and runs the message's other calls while the question waits, so another
    call, and its result, can come after the question."""
    answered = set()
    for line in _records(path, strict, reverse=True):
        content = line["message"].get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if line.get("type") == "user":
            if _turn_mark(line) is not None:
                return False  # something asked, or a mark: no call before it is the turn's now
            answered |= {b.get("tool_use_id") for b in blocks if b.get("type") == "tool_result"}
        elif line.get("type") == "assistant" and line["message"].get("model") != SYNTHETIC:
            if any(b.get("type") == "tool_use" and b.get("name") in ASKS and b.get("id") not in answered
                   for b in blocks):
                return True
    return False


def _notes(line: dict) -> Iterator[str]:
    """The texts of a record that can hold one of Claude Code's own notifications to Claude: a prompt queued for its
    next turn (a queue-operation), one attached to a turn under way, or a user message."""
    attachment = line.get("attachment")
    for text in (line.get("content"), attachment.get("prompt") if isinstance(attachment, dict) else None):
        if isinstance(text, str):
            yield text
    if line.get("type") == "user" and isinstance(line.get("message"), dict):
        yield _text_of(line["message"].get("content"))


def _started_in_background(line: dict) -> Optional[tuple]:
    """The background task a tool call's result started or set running again, as Claude Code records it: a shell run
    in the background, or moved there once it ran long (toolUseResult.backgroundTaskId), an agent started in the
    background (isAsync, its agentId) or sent more to do once it had finished (resumedAgentId), or a Monitor (taskId
    and persistent), counted as a shell. (its ID, "shell" or "agent", how many seconds it can last at most, or None).
    Never the result's words: a file Claude read, a search or a diff can hold them, Relay's own code among them, and
    every such result 2.1.314 to 2.1.337 wrote carries these fields."""
    result = line.get("toolUseResult")
    if not isinstance(result, dict):
        return None
    shell, seconds = result.get("backgroundTaskId"), None
    task = shell or (result.get("agentId") if result.get("isAsync") else None) or result.get("resumedAgentId")
    if not task and "persistent" in result:  # a Monitor, which ends at its timeout unless it's persistent
        task = shell = result.get("taskId")
        limit = result.get("timeoutMs")
        if not result["persistent"] and isinstance(limit, (int, float)):
            seconds = limit / 1000
    if isinstance(task, str) and task:
        return task, "shell" if shell else "agent", seconds
    return None


def background_said(line: dict) -> tuple:
    """What one record of a transcript says of the chat's background work, as (finished, started, waiting). The tasks
    Claude Code's notifications in it say have finished, each as (its ID, what marks the notice), and the one its
    TaskStop result says it stopped (_stopped), as (its ID, None). The task its tool result started or set running
    again (_started_in_background), as (its ID, "shell" or "agent", Claude Code's time for the record, when it stops
    counting with nothing more said, or None), or None. And the agents a notification says are waiting on work of
    their own, each as (its ID, when it stops counting, what marks the notice). Claude Code writes a notice again as
    Claude takes it up, word for word, so the mark tells a copy from another notice. Background keeps these as it reads
    a transcript a line at a time, and background_running folds them."""
    finished, waiting = [], []
    for text in _notes(line):
        if "<task-notification>" not in text:
            continue
        for note in NOTIFIED.findall(text):
            head = note.split("<result>", 1)[0]
            if WAITING.search(head):
                when = _when(line)
                until = when + WAITING_SECONDS if when else None
                waiting += [(task, until, hash(note)) for task in TASK_ID.findall(head)]
            elif TASK_DONE.search(note):
                finished += [(task, hash(note)) for task in TASK_ID.findall(note)]
    started = None
    if line.get("type") == "user" and isinstance(line.get("message"), dict):
        found = _started_in_background(line)
        if found:
            task, kind, seconds = found
            when = _when(line)
            started = (task, kind, when, when + seconds if when and seconds is not None else None)
        stopped = _stopped(line)
        if stopped:
            finished.append((stopped, None))
    return finished, started, waiting


def _stopped(line: dict) -> Optional[str]:
    """The background task a TaskStop call's result says it stopped, as Claude Code records it
    (toolUseResult: its message and task_id), or None. Never the result's words alone, which a file Claude read can
    hold."""
    result = line.get("toolUseResult")
    if isinstance(result, dict) and isinstance(result.get("message"), str) and result["message"].startswith(STOPPED):
        task = result.get("task_id")
        return task if isinstance(task, str) and task else None
    return None


def background_running(said, since: float = 0.0) -> list:
    """The background work still running, from what a transcript's records said of it, oldest first
    (background_said): each task started or set running at or after `since`, by Claude Code's time for the record that
    names it, that nothing since has said has finished and whose time isn't up. (its ID, "shell" or "agent") each.
    Claude Code's times are to the millisecond, so a second's grace places work started the moment its program did; a
    record with no time can't be placed, so with `since` it doesn't count."""
    return _in_time(_unfinished(said, since))


def _unfinished(said, since: float) -> list:
    """(its ID, "shell" or "agent", when it stops counting with nothing more said, or None) for each task the records
    leave running, oldest first. The latest word on a task is the one that counts, and a notice's copy says nothing
    new: one written after Claude sent its agent more to do would end it."""
    running, finished, seen = {}, set(), set()
    for done, start, waiting in said:
        for task, notice in done:
            if notice is None or (task, notice) not in seen:
                finished.add(task)
                seen.add((task, notice))
        if start is not None:
            task, kind, when, until = start
            if not since or (when or 0) >= since - 1.0:
                finished.discard(task)
                running[task] = (kind, until)
        for task, until, notice in waiting:
            if (task, notice) not in seen and task in running:
                finished.discard(task)
                running[task] = (running[task][0], until)
            seen.add((task, notice))
    return [(task, kind, until) for task, (kind, until) in running.items() if task not in finished]


def _in_time(unfinished: list) -> list:
    """(its ID, "shell" or "agent") for each of _unfinished's tasks whose time isn't up."""
    now = time.time()
    return [(task, kind) for task, kind, until in unfinished if until is None or now < until]


class Background:
    """The background work a chat's program runs, as its transcript says: each task started at or after `since`, by
    Claude Code's time for the record that names it, that nothing has said has finished (background_running),
    wherever in the transcript it is. A long chat's transcript runs to a hundred MB, so it isn't parsed afresh each
    time it's asked about: the first read takes it from the top, and each after only what was written since, and only
    a line that names background work at all (BACKGROUND_NAMES) is parsed. Claude Code's times don't say where a
    program's lines begin: a line can be stamped days before the one written ahead of it, so none is passed over for
    its time. The last line, while it's still being written, is kept and read whole once it ends; meanwhile it counts
    if it already reads as a record, as _tail reads it. A transcript replaced since (another inode) or shrunk is read
    from the top again; one written over in place as long or longer isn't noticed, as Claude Code only appends. The
    daemon's loop, an API request and a move each ask on threads of their own: one reads at a time, and each gets the
    whole answer."""

    def __init__(self, path: Optional[str], since: float = 0.0):
        self.path = path
        self.since = since
        self._lock = threading.Lock()
        self._seen = None    # the transcript as last read: its size, time and inode
        self._end = 0        # where its last line starts: every line before it has been read
        self._partial = b""  # that line, as far as it's written
        self._said = []      # what each line read said of background work (background_said), of those that said any
        self._unfinished = []  # what those leave running (_unfinished): which still count depends on the time

    def read(self, strict: bool = False) -> list:
        """The background work still running, oldest first: (its ID, "shell" or "agent") each. Nothing while the
        transcript can't be read; with strict, only while it's missing, and any other error raises."""
        if not self.path:
            return []
        with self._lock:
            try:
                with open(self.path, "rb") as stream:
                    found = os.fstat(stream.fileno())
                    seen = (found.st_size, found.st_mtime_ns, found.st_ino)
                    if seen != self._seen:
                        if (self._seen is None or found.st_ino != self._seen[2]
                                or found.st_size < self._end + len(self._partial)):
                            self._end, self._partial, self._said = 0, b"", []
                        self._take(stream, found.st_size)
                        last = _said(self._partial) if _names_background(self._partial) else None
                        self._unfinished = _unfinished(self._said + [last] if last else self._said, self.since)
                        self._seen = seen
            except OSError as error:
                self._seen, self._end, self._partial, self._said, self._unfinished = None, 0, b"", [], []
                if strict and not isinstance(error, FileNotFoundError):
                    raise
            return _in_time(self._unfinished)

    def _take(self, stream, size: int) -> None:
        """Read on to `size`, READ_CHUNK at a time: what each line that ends says of background work, kept; the last,
        which hasn't ended, kept to be read whole with what follows."""
        at = self._end + len(self._partial)
        stream.seek(at)
        pieces = [self._partial]
        while at < size:
            chunk = stream.read(min(READ_CHUNK, size - at))
            if not chunk:
                break
            at += len(chunk)
            first = chunk.find(b"\n")
            if first < 0:
                pieces.append(chunk)
                continue
            line = b"".join(pieces) + chunk[:first]  # the line left unfinished, now whole
            said = _said(line) if _names_background(line) else None
            if said:
                self._said.append(said)
            last = chunk.rfind(b"\n")
            self._said += _said_in(chunk, first + 1, last + 1)
            self._end += len(line) + 1 + last - first
            pieces = [chunk[last + 1:]]
        self._partial = b"".join(pieces)


def _names_background(raw: bytes) -> bool:
    """Whether a line of a transcript holds any of BACKGROUND_NAMES: else it says nothing of background work."""
    return any(name in raw for name in BACKGROUND_NAMES)


def _said(raw: bytes) -> Optional[tuple]:
    """What a line of a transcript says of background work (background_said), or None when it says none or doesn't
    read as a record."""
    line = record(raw)
    said = background_said(line) if line is not None else None
    return said if said and any(said) else None


def _said_in(data: bytes, start: int, end: int) -> list:
    """What the whole lines of data[start:end] say of background work, in order. Only a line holding one of
    BACKGROUND_NAMES is parsed, so a chunk of ordinary lines is only searched."""
    lines = set()
    for name in BACKGROUND_NAMES:
        at = data.find(name, start, end)
        while at >= 0:
            begins = data.rfind(b"\n", start, at) + 1 or start
            ends = data.find(b"\n", at, end)
            lines.add((begins, ends))
            at = data.find(name, ends + 1, end)
    found = [_said(data[begins:ends]) for begins, ends in sorted(lines)]
    return [said for said in found if said]


def background_work(path: Optional[str], since: float = 0.0, strict: bool = False) -> list:
    """The background work Claude started in the chat, at or after `since` by Claude Code's time for the result that
    names it, that Claude Code hasn't said has finished, wherever in its transcript it started: a shell or a Monitor,
    or an agent (Background). It runs in the chat's program, so a stop cuts it. Claude Code tells Claude when each
    finishes, with a task-notification naming it and its status (2.1.314, 2.1.330), and a conversation resumed after
    its program ended is told so of the work that program left. Their IDs, oldest first. The transcript's reader is
    kept, so asking again reads only what was written since; asking with another `since`, as for a program started
    again, reads it from the top. Any thread may ask."""
    if not path:
        return []
    with _readers_lock:
        reader = _readers.pop(path, None)
        if reader is None or reader.since != since:
            reader = Background(path, since)
        _readers[path] = reader
        while len(_readers) > READERS:
            del _readers[next(iter(_readers))]  # the one asked about longest ago
    return [task for task, _ in reader.read(strict)]
