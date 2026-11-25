"""Relay Host's hook and status line. Claude Code runs it for every hook event and status line update:

    /usr/bin/python3 -I Host/hook.py hook|statusline --root <host root> [--hold SECONDS]

It appends each event to spool/<session>.jsonl and returns at once, so it works the same whether the daemon is
up or down: the spool is a plain append, which the daemon reads when it next runs.

Two kinds of event wait for an answer: PermissionRequest, and PreToolUse for AskUserQuestion and ExitPlanMode.
For those the hook writes requests/<id>.json, then checks control/<id>.decision.json every 0.2 seconds for up to
--hold seconds. A screen's answer comes back as Claude Code's own hook output. When nobody answers in time the
hook prints nothing, so Claude Code shows its own dialog in the terminal. The hook never answers on its own.

-I leaves the script's own folder off sys.path, so the repository root is added here for Contracts.recorder.
Standard library only. Any failure is logged and the hook still exits 0, so it can never break a session.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import sys
import time
import traceback

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from Contracts.recorder import permission_output, plan_output, question_output  # noqa: E402

DEFAULT_HOLD = 1500.0
POLL = 0.2
HELD_TOOLS = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}
EXPIRED = "relay.request_expired"
CANCELLED = "cancelled"
# What the daemon reads from a status line update; the rest (workspace, prompt cache, ...) isn't kept.
STATUSLINE_KEYS = ("session_id", "session_name", "transcript_path", "cwd", "model", "rate_limits", "version",
                   "cost", "context_window", "effort")


def safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in str(name))[:200] or "unknown"


def append(root: Path, session: str, record: dict) -> None:
    """One line on the session's spool. Hooks run in parallel, so each line is written whole under a lock."""
    spool = Path(root) / "spool"
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(spool / f"{safe(session)}.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
    finally:
        os.close(fd)  # closing releases the lock


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    os.replace(tmp, path)


def held_kind(data: dict):
    """"permission", "question" or "plan" for the events that wait for an answer, else None."""
    event = data.get("hook_event_name")
    if event == "PermissionRequest":
        return "permission"
    if event == "PreToolUse":
        return HELD_TOOLS.get(data.get("tool_name"))
    return None


def request_id(session: str, data: dict, now: float) -> str:
    """<session>-<tool_use_id>, or <session>-<milliseconds> for a PermissionRequest, which carries no tool_use_id."""
    tail = data.get("tool_use_id") or str(int(now * 1000))
    return safe(f"{session}-{tail}")


def take_decision(control: Path, rid: str):
    path = control / f"{rid}.decision.json"
    try:
        decision = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    try:
        path.unlink()
    except OSError:
        pass
    return decision if isinstance(decision, dict) else None


def wait_decision(root: Path, rid: str, hold: float, poll: float = POLL, now=time.time, sleep=time.sleep):
    """The screen's decision, CANCELLED when the host closed the request, or None when the hold ran out."""
    control = Path(root) / "control"
    deadline = now() + hold
    while True:
        decision = take_decision(control, rid)
        if decision is not None:
            return decision
        cancel = control / f"{rid}.cancel"
        if cancel.exists():
            try:
                cancel.unlink()
            except OSError:
                pass
            return CANCELLED
        if now() >= deadline:
            return None
        sleep(poll)


def pretool_deny(message: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": message}}


def answer(kind: str, tool_input: dict, decision: dict):
    """Claude Code's hook output for a screen's decision, or None when the decision doesn't fit the request."""
    behavior = decision.get("behavior")
    message = decision.get("message") if isinstance(decision.get("message"), str) else None
    if kind == "permission":
        return permission_output(behavior, message) if behavior in ("allow", "deny") else None
    if behavior == "deny":
        return pretool_deny(message or ("The user declined to answer." if kind == "question"
                                        else "The user rejected the plan."))
    if kind == "question":
        answers = decision.get("answers")
        if isinstance(answers, list) and isinstance(tool_input.get("questions"), list):
            return question_output(tool_input, [str(a) for a in answers])
        return None
    if kind == "plan" and behavior == "allow":
        return plan_output(tool_input)
    return None


def statusline_text(data: dict) -> str:
    """<model> · 5h <n>% · 7d <n>%, leaving out a window Claude Code didn't report."""
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    parts = [str(model.get("display_name") or model.get("id") or "Claude")]
    limits = data.get("rate_limits") if isinstance(data.get("rate_limits"), dict) else {}
    for key, name in (("five_hour", "5h"), ("seven_day", "7d")):
        window = limits.get(key)
        used = window.get("used_percentage") if isinstance(window, dict) else None
        if isinstance(used, (int, float)) and not isinstance(used, bool):
            parts.append(f"{name} {used:.0f}%")
    return " · ".join(parts)


def parse(argv: list):
    mode = argv[0] if argv else None
    if mode not in ("hook", "statusline"):
        raise ValueError(f"unknown mode {mode!r}")
    root = Path(argv[argv.index("--root") + 1])
    hold = float(argv[argv.index("--hold") + 1]) if "--hold" in argv else DEFAULT_HOLD
    return mode, root, hold


def _log_error(root, mode: str) -> None:
    try:
        text = f"[{time.time()}] {mode}\n{traceback.format_exc()}\n"
        if root is None:
            sys.stderr.write(text)
            return
        Path(root).mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(Path(root) / "hook-errors.log", "a") as stream:
            stream.write(text)
    except Exception:
        pass


def main(argv: list, stdin=sys.stdin, stdout=sys.stdout, environ=os.environ, now=time.time,
         sleep=time.sleep) -> int:
    mode, root = "unknown", None
    try:
        mode, root, hold = parse(argv)
        text = stdin.read()
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {"raw": text}
        t = now()
        relay = environ.get("RELAY_SESSION") or None
        session = relay or data.get("session_id") or "unknown"
        base = {"config": environ.get("CLAUDE_CONFIG_DIR") or None, "relay": relay}
        if mode == "statusline":
            kept = {k: data[k] for k in STATUSLINE_KEYS if k in data}
            append(root, session, {"t": t, "event": "statusline", "data": kept, **base})
            stdout.write(statusline_text(data) + "\n")
            stdout.flush()
            return 0
        record = {"t": t, "event": data.get("hook_event_name") or "unknown", "data": data, **base}
        kind = held_kind(data)
        if kind is None:
            append(root, session, record)
            return 0
        tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        rid = request_id(session, data, t)
        # The request file first, so the daemon finds it when it reads the spool line that names it.
        write_json(Path(root) / "requests" / f"{rid}.json", {
            "id": rid, "session": session, "claudeSession": data.get("session_id"), "kind": kind,
            "tool": data.get("tool_name"), "input": tool_input, "toolUseId": data.get("tool_use_id"),
            "opened": t, "hold": hold, "pid": os.getpid()})
        append(root, session, dict(record, request=rid))
        decision = wait_decision(root, rid, hold, now=now, sleep=sleep)
        if decision == CANCELLED:
            return 0
        if decision is None:
            append(root, session, {"t": now(), "event": EXPIRED,
                                   "data": {"request": rid, "session_id": data.get("session_id")}, **base})
            return 0
        out = answer(kind, tool_input, decision)
        if out is not None:
            stdout.write(json.dumps(out) + "\n")
            stdout.flush()
    except Exception:
        _log_error(root, mode)
        if mode == "statusline":
            try:
                stdout.write("Relay\n")
                stdout.flush()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
