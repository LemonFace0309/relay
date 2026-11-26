"""Ingest: the hooks' spool becomes numbered events and session states.

Each poll reads the spool lines written since the last one (byte offsets live in settings, in the same transaction
as the events they produce, so no line is read twice even across a crash) and the request files the held hooks
wrote. Content comes from the hooks only: the prompt, each tool call and its result, requests, notifications and
Claude's final reply. A record that can't be handled is logged and skipped, so one bad line never stalls ingest.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Optional

from Contracts.c1_prompt_delivery import WRAPPER
from Host.config import HostConfig
from Host.db import HostDB, LIVE_STATES, request_object, rest_state, session_object, set_state, update_session

log = logging.getLogger("relay.host")

FILE_TOOLS = {"Read": "file_path", "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
              "NotebookEdit": "notebook_path"}
PATTERN_TOOLS = {"Glob": "pattern", "Grep": "pattern", "WebFetch": "url"}
EXPIRED = "relay.request_expired"
LIMIT_FALLBACK = 300.0  # how long a plan counts as limited after a rate_limit failure when no window shows why
TITLE_CHARS = 60
REQUEST_FALLBACK_AGE = 2.0  # a request file with no spool line yet is opened only once it's this old
NOT_RUN = "No result: the tool didn't run."
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # the levels `claude --effort` takes
# What Relay pastes to carry on a turn that a move, a restart or a crash cut off (Host.sessions). Ingest knows it so
# that a prompt of Charles's own fails one still waiting (Ruling 19), and Relay's own is never taken for his.
CONTINUE = ("Continue from where the previous turn stopped. Read the saved conversation and existing tool results "
            "before repeating any action.")


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def strip_wrapper(text: str) -> str:
    """Claude Code 2.1.330 wraps a long paste in <pasted_content id="X">…</pasted_content id="X"> (contract C1)."""
    match = WRAPPER.match(text)
    return match.group(2) if match else text


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def cut_title(text: str) -> str:
    """A title from what was asked: its first line, cut short with an ellipsis that shows it was cut."""
    line = " ".join(next((line for line in text.splitlines() if line.strip()), "").split())
    return line if len(line) <= TITLE_CHARS else line[:TITLE_CHARS - 1].rstrip() + "…"


# Claude Code's notifications that say what Relay's screens show by themselves.
SHOWN_ELSEWHERE = {"permission_prompt", "idle_prompt"}


def summary(tool, tool_input) -> str:
    """tool.started's summary, from the tool's input, as the API contract lists it."""
    if not isinstance(tool_input, dict):
        return ""
    if tool == "Bash":
        lines = str(tool_input.get("command") or "").strip().splitlines()
        return lines[0][:120] if lines else ""
    field = FILE_TOOLS.get(tool) or PATTERN_TOOLS.get(tool)
    value = tool_input.get(field) if field else None
    return str(value) if value else ""


def usage_from(limits: dict, now: float) -> dict:
    """The API's usage object from a status line's rate_limits. A window Claude Code didn't report is null."""
    def window(raw):
        if not isinstance(raw, dict) or not number(raw.get("used_percentage")):
            return None
        resets = raw.get("resets_at")
        return {"usedPercentage": float(raw["used_percentage"]), "resetsAt": float(resets) if number(resets) else None}
    return {"fiveHour": window(limits.get("five_hour")), "sevenDay": window(limits.get("seven_day")),
            "observedAt": now}


def exhausted(usage: Optional[dict], now: float) -> list:
    """The windows at 100% or more that haven't reset."""
    if not isinstance(usage, dict):
        return []
    found = []
    for name in ("fiveHour", "sevenDay"):
        window = usage.get(name)
        if isinstance(window, dict) and number(window.get("usedPercentage")) and window["usedPercentage"] >= 100:
            resets = window.get("resetsAt")
            if not number(resets) or resets > now:
                found.append(window)
    return found


def is_limited(usage: Optional[dict], now: float) -> bool:
    until = usage.get("limitedUntil") if isinstance(usage, dict) else None
    return bool(exhausted(usage, now)) or (number(until) and until > now)


def _same_usage(a: Optional[dict], b: Optional[dict]) -> bool:
    a, b = a or {}, b or {}
    return all(a.get(k) == b.get(k) for k in ("fiveHour", "sevenDay", "limitedUntil"))


def _alive(pid) -> bool:
    if not isinstance(pid, int) or pid < 2:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def open_requests(db: HostDB, sid: str) -> list:
    return db.rows("requests", "session = ? AND status = 'open'", (sid,), order="opened")


def close_request(db: HostDB, cfg: HostConfig, request: dict, status: str = "expired", restate: bool = False,
                  cancel: bool = True) -> None:
    """A request is no longer waiting on a screen: answered in the terminal, its turn over, or its hold run out."""
    rid = request["id"]
    db.upsert("requests", {"id": rid, "status": status, "answered": time.time()})
    db.add_event(request.get("session"), "request.answered",
                 {"id": rid, "behavior": None, "answers": None, "status": status})
    info = request.get("data") or {}
    if cancel and _alive(info.get("pid")):
        try:  # a hook still waiting on it stops now, with no answer
            (Path(cfg.control) / f"{rid}.cancel").touch()
        except OSError:
            pass
    for leftover in (Path(cfg.requests) / f"{rid}.json", Path(cfg.control) / f"{rid}.decision.json"):
        try:
            leftover.unlink()
        except OSError:
            pass
    if restate:
        session = db.get("sessions", request.get("session"))
        if session and session.get("state") == "needs_you" and not open_requests(db, session["id"]):
            set_state(db, session["id"], "running")


class Ingest:
    def __init__(self, db: HostDB, cfg: HostConfig):
        self.db = db
        self.cfg = cfg
        self._lock = threading.RLock()
        self._pending = {}  # session -> {tool_use_id: tool} for tool calls with no result yet

    def poll(self) -> int:
        """Read everything new. Returns how many spool records were handled."""
        with self._lock, self.db.transaction():
            count = self._read_spool()
            self._scan_requests()
        return count

    # Reading

    def _read_spool(self) -> int:
        count = 0
        plans = {os.path.realpath(p["config"]): p["id"] for p in self.db.rows("plans") if p.get("config")}
        conn = self.db.conn()
        for path in sorted(Path(self.cfg.spool).glob("*.jsonl")):
            key = "spool:" + path.name
            offset = int(self.db.setting(key, 0) or 0)
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            if size < offset:
                offset = 0  # the file was replaced, so everything in it is new
            if size == offset:
                continue
            with open(path, "rb") as stream:
                stream.seek(offset)
                chunk = stream.read(size - offset)
            end = chunk.rfind(b"\n") + 1
            if not end:
                continue  # a line the hook is still writing
            for line in chunk[:end].split(b"\n"):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    log.warning("ingest: skipped an unreadable line in %s", path.name)
                    continue
                if not isinstance(record, dict):
                    continue
                conn.execute("SAVEPOINT record")
                try:
                    self._record(path.stem, record, plans)
                    count += 1
                except Exception:
                    conn.execute("ROLLBACK TO record")
                    log.exception("ingest: skipped a %s record in %s", record.get("event"), path.name)
                finally:
                    conn.execute("RELEASE record")
            self.db.set_setting(key, offset + end)
        return count

    def _record(self, stem: str, record: dict, plans: dict) -> None:
        event = record.get("event")
        data = record.get("data") if isinstance(record.get("data"), dict) else {}
        t = float(record["t"]) if number(record.get("t")) else time.time()
        sid = record.get("relay") or data.get("session_id") or stem
        session = self.db.get("sessions", sid)
        config = record.get("config")
        plan = plans.get(os.path.realpath(config)) if config else None
        plan = plan or (session or {}).get("plan")
        if event == "statusline":
            self._statusline(session, plan, data, t)
            return
        if session is None and event == "SessionStart" and not record.get("relay") and plan:
            session = self._adopt(sid, data, plan, t)  # a chat one of Relay's Remote Control servers started
        if session is None:
            return  # not a session Relay started
        if self._foreign(session, record):
            self._from_another_program(session, event, data, t, record, plan)
            return
        self._handle(session, event, data, t, record, plan)

    def _handle(self, session, event, data, t, record, plan):
        handler = getattr(self, "_on_" + str(event).replace(".", "_"), None)
        if handler is not None:
            handler(session, data, t, record, plan)

    @staticmethod
    def _foreign(session: dict, record: dict) -> bool:
        """Whether the record comes from a program other than the one the row follows. A chat window's row follows
        Relay's own program for it, which carries RELAY_SESSION; a server's chat carries none."""
        remote, relay = session.get("remote"), record.get("relay")
        return (remote == "window" and not relay) or (remote == "server" and bool(relay))

    def _from_another_program(self, s, event, data, t, record, plan):
        """A hook from another program with this conversation open. When one of Relay's servers takes up a chat
        that's in a window of Relay's own (it starts, or a prompt reaches it there), the row follows that program
        from then on: Relay's prompts for its window are dropped, and Sessions.reap stops the window, so the
        conversation keeps one program. Anything else from another program, such as the server's program for a moved
        chat ending late, says nothing about the program the row follows."""
        if s.get("remote") != "window" or event not in ("SessionStart", "UserPromptSubmit") or self._stale(s, t):
            return
        log.warning("ingest: another program took up %s, so Relay's window for it gives way", s["id"])
        self.db.upsert("sessions", {"id": s["id"], "remote": "server"})
        for prompt in self.db.rows("prompts", "session = ? AND status IN ('queued', 'sent')", (s["id"],)):
            self.db.upsert("prompts", {"id": prompt["id"], "status": "failed"})
            self.db.add_event(s["id"], "prompt.status", {"id": prompt["id"], "status": "failed"})
        if s.get("state") in LIVE_STATES:
            where = s.get("title") or os.path.basename(s.get("cwd") or "") or s["id"]
            self.db.add_event(None, "notice", {"level": "warn", "text": (
                f"{where} was opened in another program on the mini, so Relay closed its own window for it.")})
        self._handle(self.db.get("sessions", s["id"]), event, data, t, record, plan)

    def _adopt(self, sid: str, data: dict, plan: str, t: float) -> dict:
        self.db.upsert("sessions", {"id": sid, "plan": plan, "cwd": data.get("cwd"), "state": "idle", "created": t,
                                    "updated": t, "transcript": data.get("transcript_path"), "remote": "server",
                                    "last_activity": t})  # begun in Claude's apps
        session = self.db.get("sessions", sid)
        self.db.add_event(sid, "session.created", {"session": session_object(session)}, t)
        return session

    @staticmethod
    def _stale(session: dict, t: float) -> bool:
        """An event from the program Relay replaced: Relay set this session starting after the event happened."""
        return session.get("state") == "starting" and t < (session.get("updated") or 0)

    # Hooks

    def _on_SessionStart(self, s, data, t, record, plan):
        fields = {"last_start": t}  # a chat its server brings back after a restart says so here
        if data.get("transcript_path"):
            fields["transcript"] = str(data["transcript_path"])
        if isinstance(data.get("model"), str) and data["model"]:
            fields["model"] = data["model"]
        update_session(self.db, s["id"], **fields)
        if data.get("source") == "compact" and s.get("state") != "starting":
            return  # auto-compaction starts the session again mid-turn; the turn carries on
        if not self._stale(s, t):
            self._pending.pop(s["id"], None)
            set_state(self.db, s["id"], "idle")

    def _on_UserPromptSubmit(self, s, data, t, record, plan):
        text = strip_wrapper(str(data.get("prompt") or ""))
        prompt = self._match_prompt(s["id"], text)
        if prompt is not None:
            self.db.upsert("prompts", {"id": prompt["id"], "status": "delivered", "delivered": t})
            self.db.add_event(s["id"], "prompt.status", {"id": prompt["id"], "status": "delivered"})
        self.db.add_event(s["id"], "message.user", {"text": text, "promptId": prompt["id"] if prompt else None})
        fields = self._mode(data)
        if prompt is None:
            fields["last_activity"] = t  # typed in Claude's apps, not pasted by Relay
        if not s.get("title"):
            title = cut_title(text)
            if title:
                fields["title"] = title
        if fields:
            update_session(self.db, s["id"], **fields)
        if not self._stale(s, t):
            if normalize(text) != normalize(CONTINUE):
                self._moved_on(s, t)
            self._end_turn(s["id"])  # after an interrupt (Escape sends no Stop) the old turn ends here
            set_state(self.db, s["id"], "running")

    def _moved_on(self, s: dict, t: float) -> None:
        """A prompt of Charles's own reached the program Relay last started for this conversation: a continue message
        still waiting there fails, so a cut-off turn never carries on after he has moved on (Ruling 19)."""
        if t < (s.get("launched") or 0):
            return  # it reached the program before
        for prompt in self.db.rows("prompts", "session = ? AND status = 'queued' AND text = ?", (s["id"], CONTINUE)):
            self.db.upsert("prompts", {"id": prompt["id"], "status": "failed"})
            self.db.add_event(s["id"], "prompt.status", {"id": prompt["id"], "status": "failed"})
            log.info("ingest: %s got a prompt of Charles's own, so its continue message failed", s["id"])

    def _on_PreToolUse(self, s, data, t, record, plan):
        tool, tid = data.get("tool_name"), data.get("tool_use_id")
        self.db.add_event(s["id"], "tool.started", {"toolUseId": tid, "tool": tool,
                                                    "summary": summary(tool, data.get("tool_input"))})
        if tid:
            self._pending.setdefault(s["id"], {})[tid] = tool
        fields = self._mode(data)
        if fields:
            update_session(self.db, s["id"], **fields)
        if record.get("request"):
            self._open_request(s, record["request"], t, data)

    def _on_PermissionRequest(self, s, data, t, record, plan):
        if record.get("request"):
            self._open_request(s, record["request"], t, data)

    def _on_PostToolUse(self, s, data, t, record, plan, ok=True):
        tool, tid = data.get("tool_name"), data.get("tool_use_id")
        error = None
        if not ok:
            raw = data.get("error")
            error = (str(raw) if raw is not None else "The tool failed.")[:500]
        self.db.add_event(s["id"], "tool.finished", {"toolUseId": tid, "tool": tool, "ok": ok, "error": error})
        if tid:
            self._pending.get(s["id"], {}).pop(tid, None)
        # The request this tool waited on is over, whether a screen or the terminal answered it.
        for request in self._open_requests(s["id"]):
            info = request.get("data") or {}
            if (tid and info.get("toolUseId") == tid) or (
                    request.get("kind") == "permission" and info.get("tool") == tool
                    and info.get("input") == data.get("tool_input")):
                self._close_request(request, restate=True)

    def _on_PostToolUseFailure(self, s, data, t, record, plan):
        self._on_PostToolUse(s, data, t, record, plan, ok=False)

    def _on_Notification(self, s, data, t, record, plan):
        # A screen already shows these two: the open request, and the session gone idle.
        if data.get("notification_type") in SHOWN_ELSEWHERE:
            return
        if data.get("message"):
            self.db.add_event(s["id"], "notice", {"text": str(data["message"])[:500], "level": "info"})

    def _on_Stop(self, s, data, t, record, plan):
        self.db.add_event(s["id"], "message.assistant", {"text": str(data.get("last_assistant_message") or "")})
        fields = self._effort(data)
        if not self._relays_turn(s["id"]):
            fields["last_activity"] = t  # the reply to a prompt typed in Claude's apps
        if fields:
            update_session(self.db, s["id"], **fields)
        if not self._stale(s, t):
            self._end_turn(s["id"])
            set_state(self.db, s["id"], "idle")

    def _on_StopFailure(self, s, data, t, record, plan):
        error = str(data.get("error") or "unknown")
        if self._stale(s, t):
            return
        self._end_turn(s["id"])
        set_state(self.db, s["id"], "error", error=error)
        if error == "rate_limit":
            self._mark_limited(plan, t)

    def _on_SessionEnd(self, s, data, t, record, plan):
        if self._stale(s, t):
            return
        self._end_turn(s["id"])
        set_state(self.db, s["id"], rest_state(s.get("state")))

    def _on_relay_request_expired(self, s, data, t, record, plan):
        request = self.db.get("requests", str(data.get("request") or ""))
        # An answer written after the hook's last look never reached Claude, so that request expired too.
        if request is not None and request.get("status") in ("open", "answered"):
            self._close_request(request, cancel=False)

    # Status line

    def _statusline(self, s, plan_id, data, t):
        if s is not None:
            fields = {}
            name = data.get("session_name")
            if isinstance(name, str) and name.strip():
                fields["title"] = name.strip()[:200]
            model = data.get("model")
            if isinstance(model, dict) and isinstance(model.get("id"), str) and model["id"]:
                fields["model"] = model["id"]
            fields.update(self._effort(data))
            if fields:
                update_session(self.db, s["id"], **fields)
        limits = data.get("rate_limits")
        plan = self.db.get("plans", plan_id) if plan_id else None
        if plan is None or not isinstance(limits, dict):
            return  # before the first reply Claude Code reports no rate_limits, which says nothing
        old = plan.get("usage") or {}
        usage = usage_from(limits, t)
        if number(old.get("limitedUntil")) and old["limitedUntil"] > t:
            usage["limitedUntil"] = old["limitedUntil"]  # a rate_limit failure counts until its time passes
        changed = not _same_usage(old, usage)
        self.db.upsert("plans", {"id": plan_id, "usage": usage})
        if changed:
            self.db.add_event(None, "plan.usage", {"plan": plan_id, "usage": usage})

    def _mark_limited(self, plan_id, t):
        plan = self.db.get("plans", plan_id) if plan_id else None
        if plan is None:
            return
        usage = dict(plan.get("usage") or {"fiveHour": None, "sevenDay": None, "observedAt": None})
        resets = [w["resetsAt"] for w in exhausted(usage, t) if number(w.get("resetsAt"))]
        usage["limitedUntil"] = max(resets) if resets else t + LIMIT_FALLBACK
        self.db.upsert("plans", {"id": plan_id, "usage": usage})
        self.db.add_event(None, "plan.usage", {"plan": plan_id, "usage": usage})

    # Prompts, requests and turns

    @staticmethod
    def _mode(data) -> dict:
        mode = data.get("permission_mode")
        return {"permission_mode": mode} if isinstance(mode, str) and mode else {}

    @staticmethod
    def _effort(data) -> dict:
        """The effort the turn ran at, which Stop and the status line report as {"level": "high"}: a moved or revived
        chat is started with it again."""
        effort = data.get("effort")
        level = effort.get("level") if isinstance(effort, dict) else None
        return {"effort": level} if level in EFFORTS else {}

    def _relays_turn(self, sid: str) -> bool:
        """Whether the turn ending began with a prompt Relay pasted, such as the continue message, rather than one
        typed in Claude's apps."""
        row = self.db.conn().execute("SELECT data FROM events WHERE session = ? AND type = 'message.user' "
                                     "ORDER BY seq DESC LIMIT 1", (sid,)).fetchone()
        return bool(row and (json.loads(row["data"]) or {}).get("promptId"))

    def _match_prompt(self, sid: str, text: str):
        target = normalize(text)
        for prompt in self.db.rows("prompts", "session = ? AND status = 'sent'", (sid,), order="sent, created"):
            if normalize(strip_wrapper(prompt.get("text") or "")) == target:
                return prompt
        return None

    def _open_requests(self, sid: str) -> list:
        return open_requests(self.db, sid)

    def _open_request(self, s: dict, rid: str, t: float, data: Optional[dict] = None) -> None:
        if self.db.get("requests", rid) is not None:
            return
        try:
            info = json.loads((Path(self.cfg.requests) / f"{rid}.json").read_text())
        except (OSError, ValueError):
            info = {}
        data = data or {}
        kind = info.get("kind") if info.get("kind") in ("permission", "question", "plan") else "permission"
        self.db.upsert("requests", {
            "id": rid, "session": s["id"], "kind": kind, "status": "open", "opened": info.get("opened") or t,
            "data": {"tool": info.get("tool") or data.get("tool_name"),
                     "input": info.get("input") if "input" in info else data.get("tool_input"),
                     "toolUseId": info.get("toolUseId") or data.get("tool_use_id"),
                     "hold": info.get("hold"), "pid": info.get("pid")}})
        self.db.add_event(s["id"], "request.opened", {"request": request_object(self.db.get("requests", rid))})
        set_state(self.db, s["id"], "needs_you")

    def _close_request(self, request: dict, status: str = "expired", restate: bool = False, cancel: bool = True):
        close_request(self.db, self.cfg, request, status, restate, cancel)

    def _end_turn(self, sid: str, note_tools: bool = True) -> None:
        """A turn ended: what it was waiting on is over, and a tool that never reported a result didn't run."""
        for request in self._open_requests(sid):
            self._close_request(request)
        pending = self._pending.pop(sid, {})
        if note_tools:
            for tid, tool in pending.items():
                self.db.add_event(sid, "tool.finished", {"toolUseId": tid, "tool": tool, "ok": False,
                                                         "error": NOT_RUN})

    def _scan_requests(self) -> None:
        """A request file whose spool line never came (the hook died between the two writes) still opens."""
        now = time.time()
        for path in Path(self.cfg.requests).glob("*.json"):
            if self.db.get("requests", path.stem) is not None:
                continue
            try:
                if now - path.stat().st_mtime < REQUEST_FALLBACK_AGE:
                    continue
                info = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            session = self.db.get("sessions", str(info.get("session") or ""))
            if session is not None and session.get("state") in ("running", "needs_you", "starting", "idle"):
                self._open_request(session, path.stem, info.get("opened") or now)
