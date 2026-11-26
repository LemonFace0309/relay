"""Claude Code's own record of a conversation, read as Relay's events.

Relay shows a conversation it didn't start, and an imported conversation's turns from before Relay first ran it,
from the JSONL record Claude Code keeps in the Claude home. A record holds about twenty kinds of line; history uses
the few a live session's hooks report: what you typed, each tool step and how it ended, and the last thing Claude
said in each turn. Subagents, meta lines, commands and compaction summaries stay out.

History events are numbered below zero in record order, so they sort before every live event and keep their numbers
as the record grows. They answer timeline requests and never go out on the event stream.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import re
import threading
from typing import Iterable, Optional

from Host.ingest import cut_title, normalize, strip_wrapper, summary as tool_summary

BASE = 10 ** 12   # history numbers run upward from -BASE
BLOCKS = 64       # numbers per record line, one for each of its content blocks
HEAD = 256 * 1024
TAIL = 512 * 1024
NOT_PROMPTS = ("<command-name>", "<command-message>", "<command-args>", "<local-command-stdout>",
               "<local-command-stderr>", "<task-notification>", "[Request interrupted by user")
# What tools wrap around a request: context to drop, and wrappers whose inside is what was asked.
REMINDER = re.compile(r"<system-reminder>.*?(?:</system-reminder>|\Z)", re.S)
THREAD = re.compile(r"<thread_history>.*?(?:</thread_history>|\Z)", re.S)
CURRENT = re.compile(r"<(current_message|cross-session-message)\b[^>]*>(.*?)(?:</\1>|\Z)", re.S)
TASK = re.compile(r'<scheduled-task\b[^>]*?\bname="([^"]*)"[^>]*>(.*?)(?:</scheduled-task>|\Z)', re.S)
PASTED = re.compile(r'<pasted_content id="([^"]+)">\n?(.*?)\n?</pasted_content id="\1">', re.S)


@dataclass
class Conversation:
    session: str
    cwd: Optional[str] = None
    title: Optional[str] = None
    started: Optional[float] = None
    updated: Optional[float] = None
    prompts: int = 0
    events: list = field(default_factory=list)
    named: Optional[str] = None   # Claude Code's own title for it, when it wrote one
    first: Optional[str] = None   # the first thing you typed
    task: Optional[str] = None    # the scheduled task it ran for, when it did, by name
    task_id: Optional[str] = None  # and by ID


def read(path: Path) -> Conversation:
    """The whole record as events, kept while the file stays the same size and age."""
    path = Path(path)
    stat = path.stat()
    key = (stat.st_mtime_ns, stat.st_size)
    with _lock:
        cached = _cache.get(path)
        if cached and cached[0] == key:
            _cache.move_to_end(path)
            return cached[1]
    with path.open("rb") as f:
        conversation = _parse(path.stem, enumerate(f))
    with _lock:
        _cache[path] = (key, conversation)
        while len(_cache) > 24:
            _cache.popitem(last=False)
    return conversation


def summary(path: Path) -> Conversation:
    """What a sessions list needs without reading the whole record: the head gives the folder, the start and the
    first prompt; the tail gives the last activity and Claude Code's latest title. No events."""
    path = Path(path)
    size = path.stat().st_size
    with path.open("rb") as f:
        if size <= HEAD + TAIL:
            found = _parse(path.stem, enumerate(f), events=False)
        else:
            head = _head(f, HEAD)
            f.seek(size - TAIL)
            tail = f.read()
            found = _parse(path.stem, enumerate(head), events=False)
            later = _parse(path.stem, enumerate(_whole_lines(tail)), events=False)
            found.updated = later.updated or found.updated
            # Only the head knows the first prompt; the tail's latest title is the newest one.
            found.named = later.named or found.named
            found.title = _title(found)
    return found


def page(events: list, before: Optional[int], limit: int) -> tuple:
    """The newest `limit` events numbered below `before`, oldest first, and whether older ones remain."""
    older = [e for e in events if before is None or e["seq"] < before]
    return older[-limit:] if limit else [], len(older) > limit


# Reading

_lock = threading.Lock()
_cache: "OrderedDict[Path, tuple]" = OrderedDict()


def _head(f, limit: int) -> list:
    """The record's first lines, until `limit` bytes are read. The line under way at the limit is read to its end:
    a prompt with photos carries them in its own line, which can be longer than the limit."""
    lines, read = [], 0
    while read < limit:
        line = f.readline()
        if not line:
            break
        lines.append(line)
        read += len(line)
    return lines


def _whole_lines(chunk: bytes) -> list:
    """The complete lines of a chunk cut from the end of a file. The first may be the end of a line cut in two."""
    lines = chunk.split(b"\n")[1:]
    return lines[:-1] if chunk and not chunk.endswith(b"\n") else lines


def _parse(session: str, lines: Iterable, events: bool = True) -> Conversation:
    conversation = Conversation(session=session)
    names = {}      # tool_use id -> tool name, for its result
    reply = None    # the open turn's latest words: (seq, t, text)
    summarised = None

    def add(seq, t, kind, data):
        if events:
            conversation.events.append({"seq": seq, "t": t if t is not None else conversation.updated or 0.0,
                                        "session": session, "type": kind, "data": data})

    def close_turn():
        nonlocal reply
        if reply:
            add(reply[0], reply[1], "message.assistant", {"text": reply[2]})
        reply = None

    for index, raw in lines:
        if b'"type"' not in raw:
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(line, dict):
            continue
        kind = line.get("type")
        if kind == "ai-title" and line.get("aiTitle"):
            conversation.named = str(line["aiTitle"])
            continue
        if kind == "summary" and line.get("summary"):
            summarised = str(line["summary"])   # older records name a conversation this way
            continue
        if kind not in ("user", "assistant") or line.get("isSidechain"):
            continue
        t = _time(line.get("timestamp"))
        if t is not None:
            conversation.started = t if conversation.started is None else min(conversation.started, t)
            conversation.updated = t if conversation.updated is None else max(conversation.updated, t)
        if conversation.cwd is None and line.get("cwd"):
            conversation.cwd = str(line["cwd"])
        base = index * BLOCKS - BASE
        content = (line.get("message") or {}).get("content")
        if kind == "user":
            asked = _prompt(line, content)
            if asked is not None:
                text, task, task_id = asked
                close_turn()
                conversation.prompts += 1
                if conversation.first is None:
                    conversation.first, conversation.task, conversation.task_id = text, task, task_id
                add(base, t, "message.user", {"text": text, "promptId": None})
                continue
            for position, block in _blocks(content):
                if block.get("type") == "tool_result":
                    tool_id = str(block.get("tool_use_id") or "")
                    failed = bool(block.get("is_error"))
                    add(base + position, t, "tool.finished",
                        {"toolUseId": tool_id, "tool": names.get(tool_id, ""), "ok": not failed,
                         "error": _text(block.get("content"))[:500] if failed else None})
        else:
            for position, block in _blocks(content):
                if block.get("type") == "text" and str(block.get("text") or "").strip():
                    reply = (base + position, t, str(block["text"]).strip())
                elif block.get("type") == "tool_use":
                    tool_id, name = str(block.get("id") or ""), str(block.get("name") or "")
                    names[tool_id] = name
                    add(base + position, t, "tool.started",
                        {"toolUseId": tool_id, "tool": name, "summary": tool_summary(name, block.get("input"))})
    close_turn()
    conversation.named = conversation.named or summarised
    conversation.title = _title(conversation)
    return conversation


def _title(conversation: Conversation) -> Optional[str]:
    """Claude Code's own title, else the scheduled task's name, else the start of the first request."""
    return conversation.named or conversation.task or cut_title(conversation.first or "") or None


def _prompt(line: dict, content) -> Optional[tuple]:
    """What was asked in a user line, and the scheduled task it ran for, by name and ID. None for tool results,
    meta lines, commands, compaction summaries and lines that are only context."""
    if line.get("isMeta") or line.get("isCompactSummary"):
        return None
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str):
        return None
    text = normalize(strip_wrapper(content))
    if not text or text.startswith(NOT_PROMPTS):
        return None
    text, task, task_id = _readable(text)
    return (text or task, task, task_id) if text or task else None


def _readable(text: str) -> tuple:
    """A request without the wrappers tools put around it: reminders and chat history dropped, a chat's current
    message, another session's message and a scheduled task's body kept. The task's ID comes back too, with its
    name made readable for a title."""
    text = PASTED.sub(lambda m: m.group(2), THREAD.sub("", REMINDER.sub("", text)))
    current = CURRENT.search(text)
    if current:
        text = current.group(2)
    task = task_id = None
    found = TASK.search(text)
    if found:
        task_id = found.group(1).strip() or None
        words = re.sub(r"[-_]+", " ", found.group(1)).strip()
        task = words[:1].upper() + words[1:] if words else None
        text = found.group(2)
    return normalize(text), task, task_id


def _blocks(content) -> list:
    if not isinstance(content, list):
        return []
    return [(min(i, BLOCKS - 1), b) for i, b in enumerate(content) if isinstance(b, dict)]


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return ""


def _time(value) -> Optional[float]:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
