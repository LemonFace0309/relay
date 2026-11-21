"""Hook and status-line recorder for the contract suite.

Claude Code runs this for every hook event and for the status line. It appends
each event to events/<session_id>.jsonl and, when a contract has left control
files under events/control/, answers permission requests, questions and plan
approvals. Standard library only: it runs under `python3 -I`.
"""
from __future__ import annotations

import fcntl
import json
import sys
import time
import traceback
from pathlib import Path


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name) or "unknown"


def record(events: Path, kind: str, data: dict, now: float) -> Path:
    events = Path(events)
    events.mkdir(parents=True, exist_ok=True)
    session = data.get("session_id") if isinstance(data, dict) else None
    path = events / f"{_safe(session) if session else 'unknown'}.jsonl"
    event = data.get("hook_event_name") if kind == "hook" and isinstance(data, dict) else None
    line = json.dumps({"t": now, "kind": kind, "event": event or kind, "data": data}) + "\n"
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return path


def permission_output(behavior: str, message: str | None = None) -> dict:
    decision = {"behavior": behavior}
    if behavior == "deny" and message:
        decision["message"] = message
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}


def question_output(tool_input: dict, labels: list) -> dict:
    answers = {q["question"]: label for q, label in zip(tool_input["questions"], labels)}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": {**tool_input, "answers": answers}}}


def plan_output(tool_input: dict) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": tool_input}}


def _read_control(events: Path, session: str, suffix: str):
    path = Path(events) / "control" / f"{_safe(session)}.{suffix}.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _take_decision(events: Path, session: str):
    path = Path(events) / "control" / f"{_safe(session)}.decision.json"
    try:
        decision = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    try:
        path.unlink()
    except OSError:
        pass
    return decision if isinstance(decision, dict) else None


def decide(events: Path, data: dict, poll: float = 0.2, limit: float = 1700.0) -> dict | None:
    session = data.get("session_id") or "unknown"
    event = data.get("hook_event_name")
    if event == "PermissionRequest":
        config = _read_control(events, session, "permission")
        if not isinstance(config, dict):
            return None
        mode = config.get("mode")
        if mode in ("allow", "deny"):
            return permission_output(mode, config.get("message"))
        if mode == "hold":
            deadline = time.time() + limit
            while True:
                decision = _take_decision(events, session)
                if decision is not None:
                    return permission_output(decision.get("behavior", "deny"), decision.get("message"))
                if time.time() >= deadline:
                    return None
                time.sleep(poll)
        return None
    if event == "PreToolUse":
        tool_input = data.get("tool_input") or {}
        if data.get("tool_name") == "AskUserQuestion":
            answers = _read_control(events, session, "answers")
            if isinstance(answers, dict) and isinstance(answers.get("labels"), list):
                return question_output(tool_input, answers["labels"])
        elif data.get("tool_name") == "ExitPlanMode":
            plan = _read_control(events, session, "plan")
            if isinstance(plan, dict) and plan.get("approve") is True:
                return plan_output(tool_input)
    return None


def _log_error(events, kind: str) -> None:
    try:
        if events is None:
            sys.stderr.write(f"[{time.time()}] {kind}\n{traceback.format_exc()}\n")
            return
        events.mkdir(parents=True, exist_ok=True)
        with open(events / "recorder-errors.log", "a") as f:
            f.write(f"[{time.time()}] {kind}\n{traceback.format_exc()}\n")
    except Exception:
        pass


def main(argv: list, stdin=sys.stdin, stdout=sys.stdout, now=time.time) -> int:
    kind = "unknown"
    events = None
    try:
        kind = argv[0]
        events = Path(argv[argv.index("--events") + 1])
        text = stdin.read()
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                data = {"raw": text}
        except ValueError:
            data = {"raw": text}
        record(events, kind, data, now())
        if kind == "hook":
            out = decide(events, data)
            if out is not None:
                stdout.write(json.dumps(out) + "\n")
        elif kind == "statusline":
            model = data.get("model")
            name = model.get("display_name") if isinstance(model, dict) else None
            stdout.write(f"relay-contracts · {name}\n" if name else "relay-contracts\n")
        stdout.flush()
    except Exception:
        _log_error(events, kind)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
